#!/usr/bin/env ruby

require "date"
require "fileutils"
require "sqlite3"
require "taglib"
require "walk"

DJPATH = "/Users/hripps/Music/DJDB"
HISTPATH = "/Users/hripps/Music/_Serato_/History Export"
DBPATH = "/Users/hripps/.music-history.sqlite"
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

dbh = SQLite3::Database.new DBPATH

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
    dbh.execute( "INSERT INTO TRACKS ('PATH','NAME','ARTIST','GENRE','SAMPLE') VALUES ('#{sanitize(path)}','#{name}','#{artist}','#{genre}','#{info[:sample]}')" )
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
dbh.execute( "SELECT DISTINCT AIRDATE FROM HISTORY ORDER BY AIRDATE DESC" ) do |row|
  db_airdates << DateTime.parse(row[0])
end
if db_airdates.length > 0
  puts "Latest session in database: #{db_airdates[0].strftime('%Y-%m-%d')}"
end

# Find any newer sessions
to_import = {}
sessions = Dir.entries(HISTPATH).select{ |file| file.end_with?('.m3u') }
puts "Found #{sessions.length} exported sessions"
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
  puts "All sessions already in database."
end
