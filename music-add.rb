#!/usr/bin/env ruby

require "fileutils"
require "i18n"
require "pathname"
require "sqlite3"
require "taglib"
require "tty-prompt"
require "walk"
# music-add is usually started through a symlink
require File.join(File.dirname(File.realpath(__FILE__)), "genre_lookup")

DL = "#{Dir.home}/Downloads"
DBT = "#{Dir.home}/Music/DJDB/Tracks"
DBS = "#{Dir.home}/Music/DJDB/Samples"
DA = "#{Dir.home}/Music/Music/Media.localized/Music"
DF = "#{Dir.home}/.music-history.sqlite"
VALID = ['mp3','m4a','wav','aiff']
FN_REGEX = /^\d+\w+.+$/

# Apple's genre codes (geID), learned from files that have both the code and the name
APPLE_GENRES = {
  2 => "Blues",
  3 => "Comedy",
  4 => "Children's Music",
  5 => "Classical",
  6 => "Country",
  7 => "Electronic",
  8 => "Holiday",
  10 => "Singer/Songwriter",
  11 => "Jazz",
  12 => "Latin",
  13 => "New Age",
  14 => "Pop",
  15 => "R&B/Soul",
  16 => "Soundtrack",
  17 => "Dance",
  18 => "Hip-Hop/Rap",
  19 => "Worldwide",
  20 => "Alternative",
  21 => "Rock",
  22 => "Christian",
  23 => "Vocal",
  24 => "Reggae",
  29 => "Anime",
  50 => "Fitness & Workout",
  51 => "K-Pop",
  53 => "Instrumental",
  1004 => "Indie Rock",
  1006 => "Punk",
  1044 => "Breakbeat",
  1046 => "Garage",
  1048 => "House",
  1049 => "Jungle/Drum'n'bass",
  1050 => "Techno",
  1051 => "Trance",
  1058 => "Electronica",
  1067 => "Traditional Folk",
  1073 => "Hip-Hop",
  1076 => "Rap",
  1117 => "Pop Latino",
  1119 => "Urbano latino",
  1133 => "Pop/Rock",
  1136 => "Contemporary R&B",
  1137 => "Disco",
  1139 => "Funk",
  1143 => "Soul",
  1152 => "Hard Rock",
  1153 => "Metal",
  1166 => "Musicals",
  1169 => "Soundtrack",
  1176 => "Vocal Pop",
  1189 => "Traditional Celtic",
  1197 => "Arabic",
  1221 => "Bossa Nova",
  1289 => "Folk",
  100014 => "Dubstep",
  100020 => "Indie Pop",
}

# Configure transliteration
I18n.config.available_locales = :en

def sanitize_filename(filename)
  # Composed characters first, or an accent stored separately turns into '?'
  return I18n.transliterate(filename.unicode_normalize(:nfc).gsub('/','-'))
end

def sanitize(text)
  return text.gsub("'","''")
end

def infer_name(filename)
  # Remove the file extension
  parts = filename.split('.')
  parts.pop(1)
  temp = parts.join('')

  # Check for a leading track number. If there isn't one, go with the name as-is
  if not temp.match(FN_REGEX)
    return I18n.transliterate(temp)
  end

  # Remove the leading track number and return the rest
  parts = temp.split(' ')
  parts.shift
  return I18n.transliterate(parts.join(' '))
end


def infer_apple_music_artist(fpath)
  dirs = Pathname(fpath).each_filename.to_a
  # Assuming a path ending in .../Artist/Album/Track
  artist = dirs[-3]
  if artist.downcase == 'compilation'
    artist = 'Various Artists'
  end
  return artist
end

def normalize(filename)
  # The Mac's file system treats these as the same name
  return filename.unicode_normalize(:nfc).downcase
end

def simplify(text)
  return text.unicode_normalize(:nfc).downcase.gsub(/[^[:alnum:]]/,'')
end

# Apple's sorting fields leave out a leading article: "City" for "The City".
# The original title and artist are still in the file and folder names.
def restore_article(sort_name, original)
  article = original[/\A(The|An|A) /i]
  return sort_name if article.nil? or sort_name.downcase.start_with?(article.downcase)
  rest = simplify(original.delete_prefix(article))
  return sort_name if rest == '' or not simplify(sort_name).start_with?(rest)
  return article + sort_name
end

def mp4_text(item_map, key)
  value = item_map.has_key?(key) ? item_map[key].to_string_list[0] : nil
  return value.nil? ? '' : value.strip
end

# New iTunes purchases only have sorting fields and a genre code, which rekordbox does not read.
# Fills in the normal fields where they are empty, and never changes one that has a value.
# Broad genres such as "Dance" are looked up on Discogs first.
def fill_m4a_tags(fpath, song)
  return unless song[:suffix] == 'm4a'
  filled = []
  note = nil
  TagLib::MP4::File.open(fpath) do |file|
    items = file.tag.item_map
    genre = song[:apple_genre]
    if genre != '' and mp4_text(items.to_h, '©gen') == ''
      genre, note = GenreLookup.improve(song[:artist], song[:title], genre)
    end
    wanted = { '©nam' => song[:title], '©ART' => song[:artist], '©gen' => genre }
    wanted.each do |key, value|
      next if value.nil? or value == '' or mp4_text(items.to_h, key) != ''
      items.insert(key, TagLib::MP4::Item.from_string_list([value]))
      filled << { '©nam' => 'title', '©ART' => 'artist', '©gen' => 'genre' }[key]
    end
    if filled.length > 0 and not file.save
      puts "    Could not save tags: #{fpath}"
      return
    end
    filled << 'NO GENRE FOUND' if mp4_text(items.to_h, '©gen') == ''
  end
  puts "    Tags: #{filled.join(', ')}" if filled.length > 0
  puts "    Genre: #{note}" if note
end

# Moves or copies a file, but never over an existing one
def place(source, folder, filename, move)
  target = File.join(folder, filename)
  if File.exist?(target)
    puts "  Skipped, already exists: #{filename}"
    return nil
  end
  move ? FileUtils.mv(source, target) : FileUtils.cp(source, target)
  return target
end

def get_info(fpath,file,suffix,apple_music)
  info = {
    :ogpath => fpath,
    :file => file,
    :suffix => suffix,
    :title => '',
    :genre => '',
    :artist => '',
    :album => '',
    :newname => '',
    :complete => false,
    :sample => false,
    :apple_genre => '',
  }
  found_name = false
  begin
    if suffix == 'm4a'
      TagLib::MP4::File.open(fpath) do |file|
        item_map = file.tag.item_map.to_h
        info[:artist] = mp4_text(item_map, '©ART')
        info[:title] = mp4_text(item_map, '©nam')
        if info[:artist] == ''
          info[:artist] = mp4_text(item_map, 'soar')
          info[:artist] = restore_article(info[:artist], infer_apple_music_artist(fpath)) if apple_music
        end
        if info[:title] == ''
          info[:title] = restore_article(mp4_text(item_map, 'sonm'), File.basename(fpath, '.*').sub(/\A(\d+-)?\d+ /,''))
        end
        info[:apple_genre] = APPLE_GENRES.fetch(item_map['geID'].to_int, '') if item_map.has_key?('geID')
      end
      if not info[:title] == '' and not info[:title].nil?
        found_name = true
      end
    else
      TagLib::FileRef.open(fpath) do |fileref|
        if not fileref.null?
          tag = fileref.tag
          if not tag.title.nil? and not tag.title == ''
            found_name = true
            info[:title]  = tag.title
            info[:genre]  = tag.genre
            info[:artist] = tag.artist
            info[:album]  = tag.album
          end
        end
      end
    end
  rescue
    puts "RESCUED: #{infer_name(file)} || #{fpath}"
    found_name = true
    info[:title] = infer_name(file)
  end
  if not found_name
    puts "INFERRED: #{infer_name(file)} || #{fpath}"
    info[:title] = infer_name(file)
  end
  if info[:artist] == '' and apple_music
    # We can infer the artist name from the filepath when the track origin is the Apple Music directories
    info[:artist] = infer_apple_music_artist(fpath)
  end
  if info[:title] != '' && info[:artist] != ''
    info[:newname] = sanitize_filename(info[:artist]) + ' - ' + sanitize_filename(info[:title]) + '.' + suffix
    info[:complete] = true
  end
  if info[:genre].downcase.include?('tool') || info[:genre].downcase.include?('sample') || info[:genre].downcase.include?('other') || info[:artist] == 'Digital DJ Tips' || suffix.downcase == 'wav'
    info[:sample] = true
  end
  return info
end

puts "Reading tracks folder..."
existing_tracks = {}
Walk.walk(DBT) do |path,dirs,files|
  files.each do |file|
    existing_tracks[normalize(file)] = 1
  end
end
puts "  Logged #{existing_tracks.length} existing tracks."

puts "Reading samples folder..."
existing_samples = {}
Walk.walk(DBS) do |path,dirs,files|
  files.each do |file|
    existing_samples[normalize(file)] = 1
  end
end
puts "  Logged #{existing_samples.length} existing samples."

puts "Handling Downloads folder..."
found  = []
errors = []
dupes  = []
Walk.walk(DL) do |path,dirs,files|
  files.each do |file|
    suffix = file.split('.')[-1].downcase
    next unless VALID.include?(suffix)
    ogpath = File.join(path,file)
    song = get_info(ogpath,file,suffix,false)
    new_filename = song[:newname] != '' ? song[:newname] : file
    existing = song[:sample] ? existing_samples : existing_tracks
    if (song[:sample] or song[:complete]) and existing.has_key?(normalize(new_filename))
      dupes << "#{ogpath} - already have '#{new_filename}'"
      next
    end
    if song[:sample] == false and song[:complete] == false
      errors << "#{ogpath} - could not infer track info; fix tags"
    end
    existing[normalize(new_filename)] = 1 if song[:sample] or song[:complete]
    found << song
  end
end
puts "  Found #{found.length} new downloaded tracks."
if dupes.length > 0
  puts "  Left in Downloads because the name is already taken:"
  dupes.each{ |dupe| puts "  - #{dupe}" }
end

if errors.length > 0
  puts "Errors encountered with new files."
  errors.each do |error|
    puts "- #{error}"
  end
  exit
end

puts "Adding new files to library directories."
found.each do |song|
  new_filename = song[:newname] != '' ? song[:newname] : song[:file]
  target = place(song[:ogpath], song[:sample] ? DBS : DBT, new_filename, true)
  next if target.nil?
  puts "  * #{new_filename}"
  fill_m4a_tags(target, song)
end

puts "Handling Apple Music folder..."
dbh = SQLite3::Database.new DF
known_apple = {}
dbh.execute( "SELECT PATH FROM ATRACKS" ) do |row|
  known_apple[row[0]] = 1
end
new_apple = {}
Walk.walk(DA) do |path,dirs,files|
  files.each do |file|
    suffix = file.split('.')[-1].downcase
    next unless VALID.include?(suffix)
    ogpath = File.join(path,file)
    next if known_apple.has_key?(ogpath)
    new_apple[ogpath] = get_info(ogpath,file,suffix,true)
  end
end
puts "  Found #{new_apple.keys.length} usable new Apple Music tracks."

prompt = TTY::Prompt.new
new_apple.keys.each do |apath|
  song = new_apple[apath]
  new_filename = song[:newname] != '' ? song[:newname] : song[:file]
  add_to_db = true
  if prompt.yes?("  Sync '#{song[:title]}' by '#{song[:artist]}'?")
    if song[:sample] == true
      if existing_samples.has_key?(normalize(new_filename))
        puts "  Cannot add new sample - naming collision: #{new_filename}"
        add_to_db = false
      else
        target = place(apath, DBS, new_filename, false)
        if target.nil?
          add_to_db = false
        else
          existing_samples[normalize(new_filename)] = 1
          puts "  Added as new sample track."
          fill_m4a_tags(target, song)
        end
      end
    elsif song[:complete] == true
      if existing_tracks.has_key?(normalize(new_filename))
        puts "  Cannot add new track - naming collision: #{new_filename}"
        add_to_db = false
      else
        target = place(apath, DBT, new_filename, false)
        if target.nil?
          add_to_db = false
        else
          existing_tracks[normalize(new_filename)] = 1
          puts "  Added as new music track."
          fill_m4a_tags(target, song)
        end
      end
    else
      puts "  Could not determine name / type for this track; skipping it - #{apath}"
      add_to_db = false
    end
  end
  if add_to_db == true
    dbh.execute( "INSERT INTO ATRACKS ('PATH') VALUES ('#{sanitize(apath)}')" )
  end
end

