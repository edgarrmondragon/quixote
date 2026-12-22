// SPDX-License-Identifier: MIT
// Independent implementation of parquet-format Encodings.md DELTA_BINARY_PACKED.
// Arrow 9b34c4a6's decoder and wraparound tests are behavior references.
#include "delta.h"
#include "delta_unpack.h"
#include <algorithm>
#include <array>
#include <bit>
#include <cstring>
#include <type_traits>
#include <utility>
#include "quixote/error.h"

namespace quixote::detail::parquet_scan {
namespace {
[[noreturn]] void Invalid(const char* message) { throw EngineError(ErrorCode::Invalid, message); }
uint64_t Unzigzag(uint64_t value) { return (value >> 1) ^ (uint64_t{0} - (value & 1)); }
// The format wraps INT32 deltas in 32 bits. DuckDB 2.0 subtracts in 64 bits
// instead, so a delta, a minimum or a first UINT32 value can need a 33rd bit.
// Values are rebuilt modulo 2^32, which restores what DuckDB was given.
unsigned WireBits(unsigned width) { return width == 32 ? 33 : 64; }

uint64_t LoadWord(const uint8_t* data, size_t bytes) {
  uint64_t value = 0;
  std::memcpy(&value, data, bytes);
  if constexpr (std::endian::native == std::endian::big) value = __builtin_bswap64(value);
  return value;
}
// One value of a group of eight, reading only that group's Width bytes.
template<unsigned Width, unsigned Index>
uint64_t UnpackOne(const uint8_t* group) {
  constexpr unsigned bit = Index * Width;
  // A window that would pass the end of the group moves back inside it.
  constexpr unsigned start = std::min(bit / 8, Width < 8 ? 0 : Width - 8), shift = bit - start * 8;
  auto value = LoadWord(group + start, std::min(Width, 8u)) >> shift;
  if constexpr (shift + Width > 64) value |= uint64_t(group[start + 8]) << (64 - shift);
  if constexpr (Width < 64) value &= (uint64_t{1} << Width) - 1;
  return value;
}
template<unsigned Width, class Word>
void UnpackGroups(const uint8_t* packed, Word* out, size_t groups) {
  for (; groups; --groups, packed += Width, out += 8)
    [&]<unsigned... I>(std::integer_sequence<unsigned, I...>) {
      ((out[I] = static_cast<Word>(UnpackOne<Width, I>(packed))), ...);
    }(std::make_integer_sequence<unsigned, 8>{});
}
template<class Word, size_t... I>
constexpr auto Unpackers(std::index_sequence<I...>) {
  return std::array{&UnpackGroups<I + 1, Word>...};
}

#if defined(QUIXOTE_HAS_DELTA_AVX2) && !defined(QUIXOTE_MASKS_PORTABLE)
bool UseAvx2() { return __builtin_cpu_supports("avx2"); }
#endif

template<class Word>
void UnpackDeltas(const uint8_t* packed, [[maybe_unused]] size_t readable, Word* out, size_t groups, unsigned width) {
  if (std::endian::native == std::endian::little && width == sizeof(Word) * 8) {
    std::memcpy(out, packed, groups * 8 * sizeof(Word));
    return;
  }
#if defined(QUIXOTE_HAS_DELTA_AVX2) && !defined(QUIXOTE_MASKS_PORTABLE)
  if (width <= 57 && UseAvx2()) return UnpackDeltasAvx2(packed, readable, out, groups, width);
#endif
  static constexpr auto unpackers = Unpackers<Word>(std::make_index_sequence<sizeof(Word) == 4 ? 33 : 64>{});
  unpackers[width - 1](packed, out, groups);
}

template<class Word>
Word AddDeltas(Word* values, size_t count, Word minimum, Word last) {
#if defined(QUIXOTE_HAS_DELTA_AVX2) && !defined(QUIXOTE_MASKS_PORTABLE)
  if (UseAvx2()) return AddDeltasAvx2(values, count, minimum, last);
#endif
  for (size_t i = 0; i < count; ++i) values[i] = last += minimum + values[i];
  return last;
}
}

uint64_t DeltaDecoder::Varint(unsigned bits) {
  uint64_t value = 0;
  for (unsigned shift = 0; shift < bits; shift += 7) {
    if (input_.empty()) Invalid("truncated Parquet delta varint");
    const auto byte = input_.front(); input_ = input_.subspan(1);
    const auto part = unsigned(byte & 127);
    if (bits - shift < 7 && part >= (1U << (bits - shift)))
      Invalid("overflowed Parquet delta varint");
    value |= uint64_t(part) << shift;
    if (!(byte & 128)) return value;
  }
  Invalid("overflowed Parquet delta varint");
}

std::span<const uint8_t> DeltaDecoder::End() const {
  auto walk = *this;
  for (auto left = remaining_ - first_; left; left -= std::min(left, mini_values_)) walk.NextMiniBlock();
  return walk.input_;
}

void DeltaDecoder::Reset(std::span<const uint8_t> data, unsigned width, uint32_t maximum_values) {
  if (width != 32 && width != 64) Invalid("invalid Parquet delta integer width");
  input_ = data; width_ = width;
  widths_ = {}; packed_ = {};
  remaining_ = mini_remaining_ = mini_count_ = mini_index_ = 0;
  first_ = false;
  // All-null pages may omit the encoded value area. Reading any value still
  // fails the remaining-count check, including malformed required pages.
  if (input_.empty()) return;
  const auto block_values = Varint(32);
  mini_count_ = Varint(32);
  if (!block_values || block_values % 128 || !mini_count_ || block_values % mini_count_)
    Invalid("invalid Parquet delta block geometry");
  mini_values_ = block_values / mini_count_;
  if (!mini_values_ || mini_values_ % 32) Invalid("invalid Parquet delta miniblock size");
  remaining_ = Varint(32);
  if (remaining_ > maximum_values) Invalid("Parquet delta count exceeds page rows");
  last_ = Unzigzag(Varint(WireBits(width_)));
  mini_index_ = mini_count_;
  first_ = remaining_ != 0;
}

void DeltaDecoder::NextMiniBlock() {
  if (mini_index_ == mini_count_) {
    minimum_ = Unzigzag(Varint(WireBits(width_)));
    if (mini_count_ > input_.size()) Invalid("truncated Parquet delta widths");
    widths_ = input_.first(mini_count_); input_ = input_.subspan(mini_count_);
    mini_index_ = 0;
  }
  // Unused widths in the last block may have arbitrary values. Validate only
  // a miniblock actually needed by the declared value count.
  packed_width_ = widths_[mini_index_++];
  if (packed_width_ > WireBits(width_)) Invalid("Parquet delta width exceeds integer width");
  const auto bytes = uint64_t(mini_values_) * packed_width_ / 8;
  if (bytes > input_.size()) Invalid("truncated Parquet delta miniblock");
  packed_ = input_.first(bytes); input_ = input_.subspan(bytes);
  mini_remaining_ = mini_values_;
}

// Extract the next count deltas of the current miniblock, without its minimum.
template<class Word>
void DeltaDecoder::Unpack(Word* out, uint32_t count) {
  while (count) {
    const auto position = mini_values_ - mini_remaining_;
    const auto* group = packed_.data() + uint64_t(position / 8) * packed_width_;
    uint32_t n = count & ~7u;
    if (position % 8 || !n) {
      // A batch can start or stop inside a group.
      std::array<Word, 8> values;
      UnpackDeltas(group, packed_width_, values.data(), 1, packed_width_);
      n = std::min(count, 8 - position % 8);
      std::copy_n(values.data() + position % 8, n, out);
    } else {
      UnpackDeltas(group, size_t(input_.data() + input_.size() - group), out, n / 8, packed_width_);
    }
    mini_remaining_ -= n; remaining_ -= n; count -= n; out += n;
  }
}

template<class Word>
void DeltaDecoder::Read(Word* out, uint32_t count) {
  if (width_ != sizeof(Word) * 8 || count > remaining_)
    Invalid("invalid Parquet delta read count or width");
  if (count && first_) {
    *out++ = static_cast<Word>(last_);
    first_ = false; --count; --remaining_;
  }
  while (count) {
    if (!mini_remaining_) NextMiniBlock();
    const auto n = std::min(count, mini_remaining_);
    const Word last = last_, minimum = minimum_;
    if (packed_width_) {
      Unpack(out, n);
      last_ = AddDeltas(out, n, minimum, last);
    } else {
      // An arithmetic progression has no carried dependency between stores;
      // the compiler can vectorize it on x86 and Apple Silicon.
      for (uint32_t i = 0; i < n; ++i) out[i] = last + Word(i + 1) * minimum;
      last_ = last + Word(n) * minimum;
      mini_remaining_ -= n; remaining_ -= n;
    }
    out += n; count -= n;
  }
}

template<class Word>
void DeltaDecoder::Skip(uint32_t count) {
  if (count > remaining_) Invalid("invalid Parquet delta read count or width");
  if (count && first_) { first_ = false; --count; --remaining_; }
  std::array<Word, 256> scratch;
  while (count) {
    if (!mini_remaining_) NextMiniBlock();
    const auto n = std::min<uint32_t>({count, mini_remaining_, packed_width_ ? uint32_t(scratch.size()) : count});
    if (packed_width_) {
      Unpack(scratch.data(), n);
      last_ = AddDeltas<Word>(scratch.data(), n, minimum_, last_);
    } else {
      last_ = Word(last_) + Word(n) * Word(minimum_);
      mini_remaining_ -= n; remaining_ -= n;
    }
    count -= n;
  }
}

void DeltaDecoder::Read(std::span<int32_t> out) {
  if (out.size() > remaining_) Invalid("invalid Parquet delta read count");
  Read(reinterpret_cast<uint32_t*>(out.data()), static_cast<uint32_t>(out.size()));
}
void DeltaDecoder::Read(std::span<int64_t> out) {
  if (out.size() > remaining_) Invalid("invalid Parquet delta read count");
  Read(reinterpret_cast<uint64_t*>(out.data()), static_cast<uint32_t>(out.size()));
}
void DeltaDecoder::Skip(uint32_t count) {
  if (width_ == 32) Skip<uint32_t>(count);
  else Skip<uint64_t>(count);
}
}  // namespace quixote::detail::parquet_scan
