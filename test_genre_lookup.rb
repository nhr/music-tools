require "minitest/autorun"
require_relative "genre_lookup"

class TestGenreLookup < Minitest::Test
  def setup
    GenreLookup.instance_variable_set(:@off, nil)
  end

  def releases(*styles)
    styles.map { |s| { 'title' => 'A - B', 'style' => s, 'format' => ['Single'] } }
  end

  # Replaces the network; the block gets the query and returns results
  def with_request(answer)
    original = GenreLookup.method(:request)
    GenreLookup.define_singleton_method(:request) { |query| answer.call(query) }
    yield
  ensure
    GenreLookup.define_singleton_method(:request, original)
  end

  def test_clear_genre
    assert_equal 'Drum & Bass', GenreLookup.pick(releases(['Drum n Bass'], ['Drum n Bass', 'House'], ['Drum n Bass']))
  end

  def test_finer_house_wins_over_house
    assert_equal 'Deep House', GenreLookup.pick(releases(['House', 'Deep House'], ['House', 'Deep House'], ['House']))
  end

  def test_plain_house
    assert_equal 'House', GenreLookup.pick(releases(['House'], ['House'], ['House', 'Deep House']))
  end

  def test_electro_is_electro_house
    assert_equal 'Electro House', GenreLookup.pick(releases(['Electro']))
  end

  def test_close_rivals_give_nothing
    assert_nil GenreLookup.pick(releases(['Techno', 'Disco'], ['Techno', 'Disco']))
  end

  def test_weak_and_unknown_give_nothing
    assert_nil GenreLookup.pick(releases(['Techno'], ['Polka'], ['Polka']))
    assert_nil GenreLookup.pick(releases(['Experimental']))
    assert_nil GenreLookup.pick([])
  end

  def test_each_style_has_one_genre
    styles = GenreLookup::STYLES.values.flatten
    assert_equal styles.uniq.length, styles.length
  end

  def test_specific_genres_are_only_renamed
    with_request(->(_) { flunk 'should not ask Discogs' }) do
      assert_equal ['Hip Hop', nil], GenreLookup.improve('A', 'B', 'Hip-Hop/Rap')
      assert_equal ['Rock', nil], GenreLookup.improve('A', 'B', 'Rock')
      assert_equal ['', nil], GenreLookup.improve('A', 'B', '')
    end
  end

  def test_vague_genre_is_replaced
    with_request(->(_) { releases(['Trance']) }) do
      assert_equal 'Trance', GenreLookup.improve('A', 'B', 'Dance')[0]
    end
  end

  def test_failures_keep_apples_genre
    with_request(->(_) { raise 'boom' }) { assert_equal 'Dance', GenreLookup.improve('A', 'B', 'Dance')[0] }
  end

  def test_a_missing_library_keeps_apples_genre
    with_request(->(_) { raise LoadError, 'openssl' }) { assert_equal 'Dance', GenreLookup.improve('A', 'B', 'Dance')[0] }
  end

  def test_unavailable_is_asked_once
    calls = 0
    with_request(->(_) { calls += 1; raise GenreLookup::Unavailable, 'no token' }) do
      assert_equal 'Dance', GenreLookup.improve('A', 'B', 'Dance')[0]
      assert_equal ['Dance', nil], GenreLookup.improve('A', 'C', 'Dance')
    end
    assert_equal 1, calls
  end

  def test_query_keeps_remix_and_drops_the_rest
    queries = []
    with_request(->(q) { queries << q; [] }) do
      GenreLookup.search('Benny Benassi & Gary Go', 'Cinema (Skrillex Remix) [feat. Gary Go]')
      GenreLookup.search('Air', 'All I Need (Radio Edit)')
    end
    assert_equal [{ artist: 'Benny Benassi', track: 'Cinema Skrillex Remix' }, { artist: 'Air', track: 'All I Need' }], queries
  end

  def test_other_artists_are_ignored_and_singles_preferred
    found = [
      { 'title' => 'Airbourne - X', 'style' => ['Hard Rock'], 'format' => ['Single'] },
      { 'title' => 'Air - Moon Safari', 'style' => ['Downtempo'], 'format' => ['Album'] },
      { 'title' => 'Air - Sexy Boy', 'style' => ['House'], 'format' => ['Single'] },
    ]
    with_request(->(_) { found }) { assert_equal [found[2]], GenreLookup.search('Air', 'Sexy Boy') }
  end

  def test_accents
    assert GenreLookup.same_artist?('Björk', 'Bjork - Debut')
  end
end
