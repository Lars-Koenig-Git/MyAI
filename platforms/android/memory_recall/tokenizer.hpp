// Gemma BPE tokenizer (byte fallback), matching Hugging Face tokenizers for
// the pinned EmbeddingGemma 2 tokenizer.json (BPE, byte fallback, no
// pre-tokenizer split). Reads the compact table that
// tools/android/memory_assets.py writes; tests/android/test_memory_assets.py
// compares both on the host.
#pragma once

#include <algorithm>
#include <cctype>
#include <iterator>
#include <cstdint>
#include <cstring>
#include <queue>
#include <stdexcept>
#include <string>
#include <unordered_map>
#include <vector>

namespace myai {

class Tokenizer {
 public:
  // The table bytes; the caller has checked both SHA-256 values in the header.
  Tokenizer(const char* table, size_t size) : data_(table, table + size) {
    size_t at = 0;
    // Magic, the SHA-256 of the tokenizer.json it was made from, the SHA-256 of the rest.
    if (data_.size() < 72 || std::memcmp(data_.data(), "MYAITOK2", 8) != 0) throw std::runtime_error("table");
    at = 72;
    const uint32_t vocab = u32(at);
    // Counts come from the file: bound them by its size before allocating.
    if (vocab == 0 || vocab > (data_.size() - at) / 2) throw std::runtime_error("vocab");
    pieces_.resize(vocab);
    for (uint32_t id = 0; id < vocab; ++id) {
      const uint16_t length = u16(at);
      pieces_[id] = bytes(at, length);
      if (utf8_length(pieces_[id]) == 1) singles_.emplace(pieces_[id], id);
    }
    const uint32_t merges = u32(at);
    if (merges > (data_.size() - at) / 12) throw std::runtime_error("merges");
    merges_.reserve(merges);
    for (uint32_t rank = 0; rank < merges; ++rank) {
      const uint32_t left = u32(at), right = u32(at), result = u32(at);
      if (left >= vocab || right >= vocab || result >= vocab) throw std::runtime_error("merge");
      merges_.push_back({key(left, right), rank, result});
    }
    std::sort(merges_.begin(), merges_.end(), [](const Merge& a, const Merge& b) { return a.pair < b.pair; });
    const uint32_t added = u32(at);
    if (added > (data_.size() - at) / 7) throw std::runtime_error("added");
    for (uint32_t i = 0; i < added; ++i) {
      const uint32_t id = u32(at);
      const bool special = byte(at) != 0;
      const uint16_t length = u16(at);
      if (id >= vocab) throw std::runtime_error("added");
      added_.push_back({bytes(at, length), id, special});
    }
    // Longest first, so a token that is a prefix of another never wins.
    std::sort(added_.begin(), added_.end(), [](const Added& a, const Added& b) { return a.text.size() > b.text.size(); });
    bos_ = u32(at);
    eos_ = u32(at);
    unk_ = u32(at);
    if (at != data_.size()) throw std::runtime_error("trailing");
    if (bos_ >= vocab || eos_ >= vocab || unk_ >= vocab) throw std::runtime_error("special");
    std::fill(std::begin(byte_ids_), std::end(byte_ids_), -1);
    for (uint32_t id = 0; id < vocab; ++id) {
      const int value = byte_piece(pieces_[id]);
      if (value >= 0) byte_ids_[value] = static_cast<int32_t>(id);
    }
    for (const auto& a : added_)
      if (a.special) special_.push_back(a.id);
    data_.clear();
    data_.shrink_to_fit();
  }

  std::vector<int32_t> encode(const std::string& text, bool add_special) const {
    std::vector<int32_t> ids;
    if (add_special) ids.push_back(static_cast<int32_t>(bos_));
    size_t start = 0, at = 0;
    while (at < text.size()) {
      const Added* match = nullptr;
      for (const auto& a : added_)
        if (!a.text.empty() && text.compare(at, a.text.size(), a.text) == 0) {
          match = &a;
          break;
        }
      if (match == nullptr) {
        ++at;
        continue;
      }
      word(text.substr(start, at - start), ids);
      ids.push_back(static_cast<int32_t>(match->id));
      at += match->text.size();
      start = at;
    }
    word(text.substr(start), ids);
    if (add_special) ids.push_back(static_cast<int32_t>(eos_));
    return ids;
  }

  // Like decode(ids, skip_special_tokens=True): "▁" to space, byte tokens to bytes.
  std::string decode(const std::vector<int32_t>& ids) const {
    std::string out, pending;
    size_t pending_tokens = 0;
    auto flush = [&]() {
      if (pending_tokens == 0) return;
      if (valid_utf8(pending)) {
        out += pending;
      } else {
        for (size_t i = 0; i < pending_tokens; ++i) out += "\xEF\xBF\xBD";
      }
      pending.clear();
      pending_tokens = 0;
    };
    for (int32_t id : ids) {
      if (id < 0 || static_cast<size_t>(id) >= pieces_.size()) throw std::runtime_error("id");
      if (std::find(special_.begin(), special_.end(), static_cast<uint32_t>(id)) != special_.end()) continue;
      const std::string& piece = pieces_[id];
      const int value = byte_piece(piece);
      if (value >= 0) {
        pending.push_back(static_cast<char>(value));
        ++pending_tokens;
        continue;
      }
      flush();
      out += replace_all(piece, "\xE2\x96\x81", " ");
    }
    flush();
    return out;
  }

 private:
  // "<0xAB>" (upper-case hex) is the byte 0xAB; anything else is -1.
  static int byte_piece(const std::string& p) {
    if (p.size() != 6 || p.compare(0, 3, "<0x") != 0 || p[5] != '>') return -1;
    int value = 0;
    for (size_t i = 3; i < 5; ++i) {
      const unsigned char c = static_cast<unsigned char>(p[i]);
      if (c >= '0' && c <= '9') value = value * 16 + (c - '0');
      else if (c >= 'A' && c <= 'F') value = value * 16 + (c - 'A' + 10);
      else return -1;
    }
    return value;
  }

  struct Merge {
    uint64_t pair;
    uint32_t rank, result;
  };
  struct Added {
    std::string text;
    uint32_t id;
    bool special;
  };
  struct Symbol {
    int32_t id;
    int prev, next;
    bool alive;
  };
  struct Candidate {
    uint32_t rank;
    int pos;
    uint32_t result;
    bool operator<(const Candidate& other) const {
      // std::priority_queue pops the largest: lowest rank, then leftmost.
      return rank != other.rank ? rank > other.rank : pos > other.pos;
    }
  };

  static uint64_t key(uint32_t left, uint32_t right) { return (static_cast<uint64_t>(left) << 32) | right; }

  const Merge* find(int32_t left, int32_t right) const {
    const uint64_t wanted = key(static_cast<uint32_t>(left), static_cast<uint32_t>(right));
    auto it = std::lower_bound(merges_.begin(), merges_.end(), wanted,
                               [](const Merge& m, uint64_t value) { return m.pair < value; });
    return it != merges_.end() && it->pair == wanted ? &*it : nullptr;
  }

  void word(const std::string& raw, std::vector<int32_t>& ids) const {
    if (raw.empty()) return;
    const std::string text = replace_all(raw, " ", "\xE2\x96\x81");
    std::vector<Symbol> symbols;
    for (size_t at = 0; at < text.size();) {
      size_t length = sequence_length(static_cast<unsigned char>(text[at]));
      if (at + length > text.size()) length = 1;
      const std::string ch = text.substr(at, length);
      auto it = singles_.find(ch);
      if (it != singles_.end()) {
        symbols.push_back({static_cast<int32_t>(it->second), 0, 0, true});
      } else {
        bool all = true;
        for (unsigned char b : ch) all = all && byte_ids_[b] >= 0;
        if (all) {
          for (unsigned char b : ch) symbols.push_back({byte_ids_[b], 0, 0, true});
        } else if (symbols.empty() || symbols.back().id != static_cast<int32_t>(unk_)) {
          symbols.push_back({static_cast<int32_t>(unk_), 0, 0, true});
        }
      }
      at += length;
    }
    const int count = static_cast<int>(symbols.size());
    for (int i = 0; i < count; ++i) {
      symbols[i].prev = i - 1;
      symbols[i].next = i + 1 < count ? i + 1 : -1;
    }
    std::priority_queue<Candidate> queue;
    for (int i = 0; i + 1 < count; ++i)
      if (const Merge* m = find(symbols[i].id, symbols[i + 1].id)) queue.push({m->rank, i, m->result});
    while (!queue.empty()) {
      const Candidate top = queue.top();
      queue.pop();
      Symbol& current = symbols[top.pos];
      if (!current.alive || current.next < 0) continue;
      Symbol& right = symbols[current.next];
      const Merge* m = find(current.id, right.id);
      if (m == nullptr || m->result != top.result) continue;
      current.id = static_cast<int32_t>(top.result);
      right.alive = false;
      current.next = right.next;
      if (right.next >= 0) symbols[right.next].prev = top.pos;
      if (current.prev >= 0)
        if (const Merge* left = find(symbols[current.prev].id, current.id))
          queue.push({left->rank, current.prev, left->result});
      if (current.next >= 0)
        if (const Merge* next = find(current.id, symbols[current.next].id))
          queue.push({next->rank, top.pos, next->result});
    }
    for (int i = 0; i >= 0 && i < count; i = symbols[i].next) ids.push_back(symbols[i].id);
  }

  static size_t sequence_length(unsigned char lead) {
    if (lead < 0x80) return 1;
    if ((lead >> 5) == 0x6) return 2;
    if ((lead >> 4) == 0xE) return 3;
    if ((lead >> 3) == 0x1E) return 4;
    return 1;
  }
  static size_t utf8_length(const std::string& s) {
    size_t n = 0;
    for (size_t at = 0; at < s.size(); at += sequence_length(static_cast<unsigned char>(s[at]))) ++n;
    return n;
  }
  static bool valid_utf8(const std::string& s) {
    for (size_t at = 0; at < s.size();) {
      const unsigned char lead = static_cast<unsigned char>(s[at]);
      size_t length = sequence_length(lead);
      if (length == 1 && lead >= 0x80) return false;
      if (at + length > s.size()) return false;
      for (size_t k = 1; k < length; ++k)
        if ((static_cast<unsigned char>(s[at + k]) >> 6) != 0x2) return false;
      at += length;
    }
    return true;
  }
  static std::string replace_all(const std::string& s, const std::string& from, const std::string& to) {
    std::string out;
    out.reserve(s.size());
    for (size_t at = 0; at < s.size();) {
      if (s.compare(at, from.size(), from) == 0) {
        out += to;
        at += from.size();
      } else {
        out += s[at++];
      }
    }
    return out;
  }

  uint32_t u32(size_t& at) const {
    need(at, 4);
    uint32_t v;
    std::memcpy(&v, data_.data() + at, 4);
    at += 4;
    return v;
  }
  uint16_t u16(size_t& at) const {
    need(at, 2);
    uint16_t v;
    std::memcpy(&v, data_.data() + at, 2);
    at += 2;
    return v;
  }
  uint8_t byte(size_t& at) const {
    need(at, 1);
    return static_cast<uint8_t>(data_[at++]);
  }
  std::string bytes(size_t& at, size_t length) const {
    need(at, length);
    std::string s(data_.data() + at, length);
    at += length;
    return s;
  }
  void need(size_t at, size_t length) const {
    if (at + length > data_.size()) throw std::runtime_error("truncated");
  }

  std::vector<char> data_;
  std::vector<std::string> pieces_;
  std::unordered_map<std::string, uint32_t> singles_;
  std::vector<Merge> merges_;
  std::vector<Added> added_;
  std::vector<uint32_t> special_;
  int32_t byte_ids_[256];
  uint32_t bos_ = 0, eos_ = 0, unk_ = 0;
};

}  // namespace myai
