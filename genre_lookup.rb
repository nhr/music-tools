# Finds a more specific genre on Discogs for tracks that only have a broad one.
# Used by music-add.rb. It never raises: without a clear answer it keeps the broad genre.

require "json"
require "open3"
require "timeout"
require "uri"

module GenreLookup
  # Apple genres that say too little to be useful in a DJ set
  VAGUE = ['Dance', 'Electronic', 'Electronica', 'R&B/Soul', 'Vocal']

  # Apple's other names, in the names used in the library
  RENAME = {
    'Hip-Hop/Rap' => 'Hip Hop',
    'Hip-Hop' => 'Hip Hop',
    'Rap' => 'Hip Hop',
    'Contemporary R&B' => 'R&B',
    "Jungle/Drum'n'bass" => 'Drum & Bass',
    'Breakbeat' => 'Breaks / Breakbeat / UK Bass',
    'Garage' => 'UK Garage / Bassline',
    'Pop/Rock' => 'Rock',
    'Vocal Pop' => 'Pop',
    'Pop Latino' => 'Latin Pop',
    'Urbano latino' => 'Latin Pop',
    'Musicals' => 'Soundtrack',
    'Worldwide' => 'World',
  }

  # Library genre => Discogs styles. Styles that are not listed are ignored.
  STYLES = {
    'House' => ['House', 'Garage House', 'Italo House', 'Hard House', 'Ghetto House', 'French House', 'Hip-House', 'Acid House'],
    'Electro House' => ['Electro House', 'Electro', 'Electroclash'],
    'Progressive House' => ['Progressive House'],
    'Deep House' => ['Deep House'],
    'Tech House' => ['Tech House'],
    'Tropical House' => ['Tropical House'],
    'Future House' => ['Future House'],
    'Bass House' => ['Bass House'],
    'Afro House' => ['Afro House'],
    'Nu Disco' => ['Nu-Disco'],
    'Disco' => ['Disco', 'Italo-Disco'],
    'Dance Pop' => ['Dance-pop', 'Hyperpop', 'Hi NRG'],
    'Eurodance' => ['Eurodance', 'Euro House', 'Europop', 'Italodance', 'Eurobeat'],
    'Synth-pop' => ['Synth-pop', 'Synthwave'],
    'New Wave' => ['New Wave'],
    'Techno' => ['Techno', 'Acid', 'Dub Techno'],
    'Hard Techno' => ['Hard Techno'],
    'Trance' => ['Trance', 'Progressive Trance', 'Tech Trance'],
    'Psy-Trance' => ['Psy-Trance'],
    'Drum & Bass' => ['Drum n Bass'],
    'Jungle' => ['Jungle'],
    'Dubstep' => ['Dubstep'],
    'Trap' => ['Trap'],
    'Grime' => ['Grime'],
    'Future Bass' => ['Future Bass'],
    'Moombahton' => ['Moombahton'],
    'Hardstyle' => ['Hardstyle'],
    'UK Garage / Bassline' => ['UK Garage', 'Speed Garage', 'Bassline'],
    'Breaks / Breakbeat / UK Bass' => ['Breaks', 'Breakbeat', 'Progressive Breaks', 'Big Beat', 'Bass Music'],
    'Trip-Hop' => ['Trip Hop'],
    'Downtempo' => ['Downtempo', 'IDM', 'Chillwave'],
    'Ambient' => ['Ambient', 'Ambient House'],
    'Industrial' => ['Industrial', 'EBM'],
    'Indie Dance' => ['Dance-punk', 'Indietronica'],
    'Electro Swing' => ['Electro Swing'],
    'Hip Hop' => ['Hip Hop', 'Pop Rap', 'Boom Bap', 'Conscious', 'Gangsta', 'Crunk'],
    'R&B' => ['Contemporary R&B', 'RnB/Swing'],
    'Soul' => ['Soul', 'Neo Soul'],
    'Funk' => ['Funk', 'P.Funk'],
    'Alternative' => ['Alternative Rock'],
    'Indie Rock' => ['Indie Rock'],
    'Indie Pop' => ['Indie Pop'],
    'Rock' => ['Pop Rock', 'Soft Rock', 'Classic Rock'],
    'Jazz' => ['Contemporary Jazz', 'Smooth Jazz', 'Latin Jazz', 'Vocal Jazz'],
    'Dancehall' => ['Dancehall', 'Ragga'],
    'Reggae' => ['Reggae', 'Roots Reggae', 'Dub'],
    'Reggaeton' => ['Reggaeton'],
  }
  GENRE_OF = STYLES.flat_map { |genre, styles| styles.map { |style| [style, genre] } }.to_h
  HOUSE = ['Electro House', 'Progressive House', 'Deep House', 'Tech House', 'Tropical House', 'Future House', 'Bass House', 'Afro House', 'Nu Disco']

  SINGLES = ['Single', 'EP', 'Maxi-Single', '12"', '7"']
  TOKEN_REF = 'op://Private/Discogs/api token'
  CURL = '/usr/bin/curl'
  TOKEN_WAIT = 60 # seconds to approve the 1Password prompt

  class Unavailable < StandardError; end

  module_function

  # The genre to write for a track, and a note to show. The genre is never empty if Apple's was not.
  def improve(artist, title, apple_genre)
    plain = RENAME.fetch(apple_genre, apple_genre)
    return [plain, nil] unless VAGUE.include?(apple_genre)
    return [plain, nil] if @off
    results = search(artist, title)
    genre = pick(results)
    return [genre, "#{genre}, from Discogs (was #{apple_genre})"] if genre
    styles = count_styles(results).first(3).map(&:first)
    return [plain, styles.empty? ? "#{plain}, not found on Discogs" : "#{plain}, Discogs is not clear: #{styles.join(', ')}"]
  rescue Unavailable => e
    @off = true # say it once, then leave Discogs alone for the rest of this run
    return [plain, "#{plain}, Discogs lookups are off: #{e.message}"]
  rescue StandardError, LoadError => e
    return [plain, "#{plain}, Discogs lookup failed: #{e.class}"]
  end

  # Releases of this song by this artist; singles only, if there are any
  def search(artist, title)
    artist = artist.split(/,|&| ft\.? | feat\.? | x | vs\.? /i)[0].to_s.strip
    # A remix can be another genre than the original, so its name has to match too
    remix = title.scan(/[\(\[]([^\)\]]+)[\)\]]/).flatten.find { |x| x =~ /remix|bootleg|rework|\bmix\b/i and x !~ /original|radio|extended/i }
    song = title.sub(/\s*[\(\[].*/, '').strip
    return [] if artist == '' or song == ''
    found = request(artist: artist, track: [song, remix].compact.join(' '))
    found = found.select { |r| same_artist?(artist, r['title'].to_s) }
    singles = found.select { |r| (SINGLES & Array(r['format'])).any? }
    return singles.empty? ? found : singles
  end

  def plain_text(text)
    return text.unicode_normalize(:nfkd).gsub(/\p{Mn}/, '').downcase.gsub(/[^[:alnum:]]+/, ' ').strip
  end

  # Discogs titles are "Artist - Release"; compilations say "Various"
  def same_artist?(artist, release)
    release = plain_text(release)
    return true if release.start_with?('various')
    return " #{release} ".include?(" #{plain_text(artist)} ")
  end

  def count_styles(results)
    return results.flat_map { |r| Array(r['style']).uniq }.tally.sort_by { |_, count| -count }
  end

  # One genre has to stand out: on at least half of the releases, with no other genre close behind
  def pick(results)
    return nil if results.empty?
    counts = Hash.new(0)
    results.each { |r| Array(r['style']).map { |s| GENRE_OF[s] }.compact.uniq.each { |g| counts[g] += 1 } }
    return nil if counts.empty?
    genre, count = counts.max_by { |_, c| c }
    if genre == 'House'
      finer = counts.select { |g, c| HOUSE.include?(g) and c >= 0.5 * count }.max_by { |_, c| c }
      genre, count = finer if finer
    end
    return nil if count < 0.5 * results.length
    rivals = counts.reject { |g, _| g == genre or (g == 'House' and HOUSE.include?(genre)) }
    return nil if rivals.values.any? { |c| c >= 0.75 * count }
    return genre
  end

  # Read from 1Password when first needed, and never stored
  def token
    @token ||= begin
      out = ''
      Open3.popen2('op', 'read', ENV.fetch('DISCOGS_TOKEN_REF', TOKEN_REF), err: File::NULL) do |stdin, stdout, process|
        stdin.close
        begin
          Timeout.timeout(TOKEN_WAIT) { out = stdout.read.strip }
        rescue Timeout::Error
          Process.kill('TERM', process.pid)
        end
      end
      raise Unavailable, 'no token from 1Password' if out == ''
      out
    rescue Errno::ENOENT
      raise Unavailable, '1Password command line tool not found'
    end
  end

  # Discogs allows 60 requests a minute
  def request(query)
    key = token
    wait = 1.05 - (Process.clock_gettime(Process::CLOCK_MONOTONIC) - (@last || -2))
    sleep(wait) if wait > 0
    @last = Process.clock_gettime(Process::CLOCK_MONOTONIC)
    url = 'https://api.discogs.com/database/search?' + URI.encode_www_form(query.merge(type: 'release', per_page: 15))
    # macOS's own curl: Ruby's HTTPS support stops working when Homebrew removes its OpenSSL.
    # The token goes in through stdin, so that it does not show up in the process list.
    config = %(header = "Authorization: Discogs token=#{key}"\nuser-agent = "music-add-genre/1.0"\n)
    out, _, process = Open3.capture3(CURL, '-q', '--silent', '--connect-timeout', '5', '--max-time', '20', '--write-out', "\n%{http_code}", '--config', '-', url, stdin_data: config)
    raise Unavailable, 'could not reach Discogs' unless process.success?
    body, _, code = out.rpartition("\n")
    raise Unavailable, 'Discogs did not accept the token' if code == '401'
    raise Unavailable, 'too many requests' if code == '429'
    raise "HTTP #{code}" unless code == '200'
    return JSON.parse(body).fetch('results', [])
  end
end
