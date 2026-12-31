#!/usr/bin/env ruby

# Keeps the track list and performance history up to date.
#
# Only performances are recorded, not every session:
# - Serato: export a session to History Export to mark it as a performance.
# - rekordbox: tick performances in the list shown by this script. Answers are remembered.
#
# Options: --review  show every rekordbox session again, to change earlier answers
#          --all     also list rekordbox sessions with fewer than 5 tracks

require "date"
require "fileutils"
require "json"
require "open3"
require "sqlite3"
require "taglib"
require "tty-prompt"
require "walk"

DJPATH = "/Users/hripps/Music/DJDB"
HISTPATH = "/Users/hripps/Music/_Serato_/History Export"
DBPATH = ENV.fetch("MUSIC_HISTORY_DB", "/Users/hripps/.music-history.sqlite")
RBHELPER = File.join(File.dirname(File.realpath(__FILE__)), "rekordbox_history.py")
MIN_TRACKS = 5
DATEFMT = "%Y-%m-%d"
VALID = ['mp3','m4a','wav','aiff']
FN_REGEX = /^\d+\w+.+$/
IN_REGEX = /^\d+\/\d+\/\d+$/
ID_REGEX = /^\d+\/\d+\/\d+, \d+:\d+:\d+ \w+$/
SD_REGEX = /^\d+:\d+:\d+ \w+$/

# Pulls track records & metadata from #EXTM3U files
def read_m3u(fpath)
  tracks = []
  lines  = File.readlines(fpath)
  lcount = lines.length - 1
  in_record = false
  track_idx = 0
  (0..lcount).each do |i|
    line = lines[i].strip

    # Skip blank lines
    next if line == ''

    # Sanity check first line
    if i == 0
      if line != '#EXTM3U'
        puts "Error in #{fpath} - expected '#EXTM3U' but got '#{line}'"
      else
        next
      end
    end

    # Handle extended info lines
    if line.start_with?('#EXTINF')
      if in_record == true
        puts "Parse error 1 in #{fpath} - incomplete previous record"
        exit
      end
      colon_idx = line.index(':')
      comma_idx = line.index(',')
      hyphen_idx = line.index(' - ')
      unless colon_idx == 7
        puts "Parse error 2 in #{fpath} - malformed extended info line #{i + 1}"
        exit
      end
      duration = line.slice((colon_idx + 1)..(comma_idx - 1))
      artist = ''
      title  = ''
      if hyphen_idx == nil
        # Assume track has a title but no artist
        title = line.slice((comma_idx + 1)..-1)
      else
        artist = line.slice((comma_idx + 1)..(hyphen_idx - 1))
        title = line.slice((hyphen_idx + 3)..-1)
      end
      tracks[track_idx] = { :duration => duration, :artist => artist, :title => title, :path => '', :streamed => false }
      in_record = true
    elsif line.start_with?('/')
      if in_record == false
        puts "Parse error 3 in #{fpath} - no metadata preceding line #{i + 1}"
        exit
      end
      tracks[track_idx][:path] = line
      track_idx = track_idx + 1
      in_record = false
    elsif line.start_with?('_')
      if in_record == false
        puts "Parse error 3 in #{fpath} - no metadata preceding line #{i + 1}"
        exit
      end
      # This is a temp file from one of the streaming services.
      tracks[track_idx][:streamed] = true
      track_idx = track_idx + 1
      in_record = false
    end
  end
  return tracks
end

def infer_name(filename)
  # Remove the file extension
  parts = filename.split('.')
  parts.pop(1)
  temp = parts.join('')

  # Check for a leading track number. If there isn't one, go with the name as-is
  if not temp.match(FN_REGEX)
    return temp
  end

  # Remove the leading track number and return the rest
  parts = temp.split(' ')
  parts.shift
  return parts.join(' ')
end

def sanitize(text)
  return text.gsub("'","''")
end

# This assumes a 'time' string of the formet "%H:%m:%s EST"
def make_date(date,time)
  fixed_time = time.split(' ')[0]
  return "#{date} #{fixed_time}"
end

def get_stored_records(dbh)
  stored_tracks = {}
  dbh.execute( "SELECT PATH, NAME, ARTIST, GENRE, RECORD, OLD_PATH FROM TRACKS" ) do |row|
    stored_tracks[row[0]] = {
      :title => row[1],
      :artist => row[2],
      :genre => row[3],
      :record => row[4],
      :old_path => row[5],
      :path => row[0],
    }
  end
  return stored_tracks
end

def read_rekordbox
  out, err, status = Open3.capture3(RBHELPER)
  return JSON.parse(out) if status.success?
  puts "Could not read rekordbox history; skipping it. #{err.lines.last}"
  return []
rescue SystemCallError => e
  puts "Could not read rekordbox history; skipping it. #{e.message}"
  return []
end

def describe(session)
  day   = "#{session['weekday']} #{session['date']}"
  parts = [session['imported'] ? "#{day} loaded, time unknown" : "#{day} #{session['start']}-#{session['end']}"]
  parts << "#{session['tracks'].length} tracks"
  if session['follows'].length > 0
    parts << 'follows ' + session['follows'].first(3).map{ |c| "#{c['name']} #{c['played']}/#{c['size']}" }.join(', ')
  else
    parts << 'starts ' + session['tracks'].first(2).map{ |t| t['title'][0,24] }.join(', ')
  end
  parts << "same tracks as #{session['same_as'].sub('HISTORY ','')}" if session['same_as']
  return parts.join(' | ')
end

# Replaces whatever is stored for this session
def store_session(dbh, session, airdate)
  dbh.execute("DELETE FROM HISTORY WHERE SESSION = ?", [session['id']])
  start_time = 0
  session['tracks'].each do |track|
    # Use the names in TRACKS, since music-report.rb looks plays up by artist and title
    known  = dbh.get_first_row("SELECT ARTIST, NAME FROM TRACKS WHERE PATH = ?", [track['path']])
    artist = known.nil? ? track['artist'] : known[0]
    title  = known.nil? ? track['title'] : known[1]
    end_time = start_time + track['duration']
    dbh.execute("INSERT INTO HISTORY (AIRDATE,ARTIST,TRACK,TRACK_PATH,STREAMED,REL_START,REL_END,SESSION) VALUES (?,?,?,?,0,?,?,?)",
                [airdate, artist, title, track['path'], start_time, end_time, session['id']])
    start_time = end_time
  end
  dbh.execute("INSERT OR REPLACE INTO SESSIONS (SESSION,AIRDATE,PERFORMANCE,TRACKS) VALUES (?,?,1,?)", [session['id'], airdate, session['tracks'].length])
end

def valid_date?(text)
  return text.match?(/\A\d{4}-\d{2}-\d{2}\z/) && Date.valid_date?(*text.split('-').map(&:to_i))
end

def sync_rekordbox(dbh, review, all)
  sessions = read_rekordbox
  return if sessions.empty?
  answers = {}
  dbh.execute("SELECT SESSION, AIRDATE, PERFORMANCE, TRACKS FROM SESSIONS") do |row|
    answers[row[0]] = { :date => row[1], :performance => row[2] == 1, :tracks => row[3] }
  end

  # A session that was still going at the last sync may have more tracks now
  sessions.each do |s|
    answer = answers[s['id']]
    if answer and answer[:performance] and s['tracks'].length > answer[:tracks]
      dbh.transaction { store_session(dbh, s, answer[:date]) }
      puts "* updated #{answer[:date]}: now #{s['tracks'].length} tracks"
    end
  end

  open = review ? sessions : sessions.reject{ |s| answers.has_key?(s['id']) }
  short = all || review ? [] : open.select{ |s| s['tracks'].length < MIN_TRACKS }
  open -= short
  puts "Found #{sessions.length} rekordbox sessions; #{open.length} to look at#{short.empty? ? '' : ", #{short.length} with under #{MIN_TRACKS} tracks not shown"}"
  return if open.empty?
  if not $stdin.tty?
    puts "Run this in a terminal to choose the performances."
    return
  end

  # Sessions that follow a crate in order come first. They can be performances or rehearsals, so none are ticked.
  open = open.sort_by{ |s| [-s['follows'].sum{ |c| c['played'] }, s['date'], s['start']] }
  choices = open.map{ |s| { :name => describe(s), :value => s } }
  ticked = open.each_index.select{ |i| answers.dig(open[i]['id'], :performance) }.map{ |i| i + 1 }
  prompt = TTY::Prompt.new(:interrupt => :exit)
  picked = prompt.multi_select("Which were performances? (space to tick, enter when done)", choices, :per_page => 25, :echo => false, :default => ticked)

  dates = {}
  picked.each do |s|
    earlier = answers.dig(s['id'], :performance) ? answers[s['id']][:date] : nil
    dates[s['id']] = earlier || s['date']
    next if not s['imported'] or earlier
    dates[s['id']] = prompt.ask("Date played? #{s['tracks'].length} tracks, loaded on #{s['date']}:", :default => s['date']) do |q|
      q.validate(->(v) { valid_date?(v) }, "Use YYYY-MM-DD")
    end
  end
  rest = open - picked
  dropped = rest.select{ |s| answers.dig(s['id'], :performance) }
  fresh = rest.reject{ |s| answers.has_key?(s['id']) }
  hide = !review && fresh.length > 0 && prompt.yes?("Remember the other #{fresh.length} as not performances?", :default => false)

  dbh.transaction do
    picked.each{ |s| store_session(dbh, s, dates[s['id']]) }
    (dropped + (hide ? fresh : [])).each do |s|
      dbh.execute("DELETE FROM HISTORY WHERE SESSION = ?", [s['id']])
      dbh.execute("INSERT OR REPLACE INTO SESSIONS (SESSION,AIRDATE,PERFORMANCE,TRACKS) VALUES (?,?,0,?)", [s['id'], s['date'], s['tracks'].length])
    end
  end
  puts "Performances saved: #{picked.length}#{dropped.empty? ? '' : ", removed: #{dropped.length}"}"
end

FileUtils.cp(DBPATH, "#{DBPATH}.backup")
dbh = SQLite3::Database.new DBPATH
dbh.execute("CREATE TABLE IF NOT EXISTS SESSIONS (SESSION TEXT PRIMARY KEY, AIRDATE DATE, PERFORMANCE INTEGER, TRACKS INTEGER)")
if not dbh.table_info("HISTORY").any?{ |c| c['name'] == 'SESSION' }
  dbh.execute("ALTER TABLE HISTORY ADD COLUMN SESSION TEXT") # stays empty for Serato exports
end
# Earlier versions stored 'true' and 'false', which music-report.rb does not count as 1 and 0
dbh.execute("UPDATE TRACKS SET SAMPLE = CASE SAMPLE WHEN 'true' THEN 1 ELSE 0 END WHERE SAMPLE IN ('true','false')")

# Get an updated list of songs in the collection
current_tracks = {}
inferred_count = 0
Walk.walk(DJPATH) do |path,dirs,files|
  samples = path.include?("DJDB/Samples") ? true : false
  files.each do |file|
    suffix = file.split('.')[-1].downcase
    fpath = File.join(path,file)
    if not VALID.include?(suffix)
      puts "File should not be in library: #{fpath}" if file != '.DS_Store'
      next
    end
    found_name = false
#    begin
      artist = ''
      title = ''
      genre = ''
      if suffix == 'm4a'
        TagLib::MP4::File.open(fpath) do |file|
          item_map = file.tag.item_map.to_h
          artist_key = item_map.has_key?('©ART') ? '©ART' : 'soar'
          title_key = item_map.has_key?('©nam') ? '©nam' : 'sonm'
          artist = item_map[artist_key].nil? ? '' : item_map[artist_key].to_string_list[0]
          title = item_map[title_key].nil? ? '' : item_map[title_key].to_string_list[0]
        end
      else
        TagLib::FileRef.open(fpath) do |fileref|
          if not fileref.null?
            tag = fileref.tag
            artist = tag.artist
            title = tag.title
            genre = tag.genre
          end
        end
      end
      if not title.nil? and not title == ''
        found_name = true
        current_tracks[fpath] = { :title => title, :genre => genre, :artist => artist, :sample => samples }
      end
#    rescue
#      puts "RESCUED: #{infer_name(file)} || #{fpath}"
#      found_name = true
#      inferred_count += 1
#      current_tracks[fpath] = { :title => infer_name(file), :genre => 'UNKNOWN', :artist => 'UNKNOWN', :sample => samples }
#    end
    if not found_name
      puts "INFERRED: #{infer_name(file)} || #{fpath}"
      inferred_count += 1
      current_tracks[fpath] = { :title => infer_name(file), :genre => 'UNKNOWN', :artist => 'UNKNOWN', :sample => samples }
    end
  end
end
puts "Current tracks and samples on disk: #{current_tracks.length}"

# Get an updated list of songs in the database
stored_tracks = get_stored_records(dbh)
puts "Current tracks in database: #{stored_tracks.length}"

# Delete tracks from the DB that are no longer in the collection
delete_tracks = stored_tracks.select{ |k,v| not current_tracks.has_key?(k) }
puts "Tracks to be deleted from database: #{delete_tracks.keys.length}"
if not delete_tracks.empty?
  delete_tracks.each do |path,name|
    dbh.execute( "DELETE FROM 'TRACKS' WHERE PATH = '#{sanitize(path)}'" )
  end
end

# Add tracks to the DB that are new to the collection
add_tracks = current_tracks.select{ |k,v| not stored_tracks.has_key?(k) }
puts "Tracks to be added to database: #{add_tracks.keys.length}"
if not add_tracks.empty?
  add_tracks.each do |path,info|
    genre = sanitize(info[:genre])
    artist = sanitize(info[:artist])
    name  = sanitize(info[:title])
    dbh.execute( "INSERT INTO TRACKS ('PATH','NAME','ARTIST','GENRE','SAMPLE') VALUES ('#{sanitize(path)}','#{name}','#{artist}','#{genre}',#{info[:sample] ? 1 : 0})" )
  end
end

# Update tracks where the genre was changed.
update_tracks = current_tracks.select{ |k,v| stored_tracks.has_key?(k) and not v[:genre] == stored_tracks[k][:genre] }
puts "Tracks with genre updates: #{update_tracks.keys.length}"
if not update_tracks.empty?
  update_tracks.each do |path,info|
    genre = sanitize(info[:genre])
    dbh.execute( "UPDATE TRACKS SET GENRE = '#{genre}' WHERE PATH = '#{sanitize(path)}'" )
  end
end

# Get the latest import date in the DB
db_airdates = []
dbh.execute( "SELECT DISTINCT AIRDATE FROM HISTORY WHERE SESSION IS NULL ORDER BY AIRDATE DESC" ) do |row|
  db_airdates << DateTime.parse(row[0])
end
if db_airdates.length > 0
  puts "Latest Serato session in database: #{db_airdates[0].strftime('%Y-%m-%d')}"
end

# Find any newer sessions
to_import = {}
sessions = Dir.entries(HISTPATH).select{ |file| file.end_with?('.m3u') }
puts "Found #{sessions.length} exported Serato sessions"
sessions.each do |session|
  date_parts = File.basename(session,'.m3u').split('-').map{ |n| n.to_i.to_s.rjust(2,"0") }
  session_date = "20#{date_parts[2]}-#{date_parts[0]}-#{date_parts[1]}"
  if not db_airdates.include?(DateTime.parse(session_date))
    to_import[session_date] = File.join(HISTPATH,session)
  end
end

# If we have new sessions, load them in.
if to_import.keys.length > 0
  puts "Adding new sessions:"

  to_import.keys.sort.each do |session|
    puts "* #{session}"
  end
  to_import.keys.sort.each do |date|
    playlist = read_m3u(to_import[date])

    start_time = 0
    playlist.each do |track|
      insert_fields = ['AIRDATE','ARTIST','TRACK','TRACK_PATH','STREAMED','REL_START','REL_END']
      artist   = track[:artist]
      title    = track[:title]
      duration = track[:duration].to_i
      path     = track[:path]
      streamed = track[:streamed] == true ? 1 : 0
      end_time = duration + start_time
      insert_values = [date,sanitize(artist),sanitize(title),sanitize(path),streamed.to_s,start_time.to_s,end_time.to_s]

      insert = insert_fields.join("','")
      values = insert_values.join("','")

      dbh.execute( "INSERT INTO 'HISTORY' ('#{insert}') VALUES ('#{values}')" )
      start_time = end_time
    end
  end
else
  puts "All exported Serato sessions already in database."
end

sync_rekordbox(dbh, ARGV.include?("--review"), ARGV.include?("--all"))
