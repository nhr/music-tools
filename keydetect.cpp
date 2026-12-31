// Reads mono s16le PCM on stdin; argv[1] = sample rate. Prints the Camelot key, or "-" for silence.
#include <keyfinder/keyfinder.h>
#include <cstdio>
#include <cstdlib>
#include <cstdint>
#include <vector>
int main(int c, char** v) {
  if (c < 2) return 2;
  std::vector<int16_t> s; int16_t b[65536]; size_t n;
  while ((n = fread(b, 2, 65536, stdin)) > 0) s.insert(s.end(), b, b + n);
  if (s.empty()) return 3;
  KeyFinder::AudioData a; a.setFrameRate(atoi(v[1])); a.setChannels(1); a.addToSampleCount(s.size());
  for (size_t i = 0; i < s.size(); i++) a.setSample(i, s[i] / 32768.0);
  static KeyFinder::KeyFinder k;
  // enum order: A maj, A min, Bb maj, Bb min, ... Ab maj, Ab min, silence
  static const char* m[] = {"11B","8A","6B","3A","1B","10A","8B","5A","3B","12A","10B","7A","5B","2A","12B","9A","7B","4A","2B","11A","9B","6A","4B","1A","-"};
  int r = (int)k.keyOfAudio(a); if (r < 0 || r > 24) return 4; puts(m[r]);
}
