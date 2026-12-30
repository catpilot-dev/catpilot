#pragma once

// Header-only helpers for the optional CanSpeedBus2Kbps param (see pandad.cc).
// Kept inline so the C++ test target (links libpanda only) can use them.

#include <cstdint>
#include <optional>
#include <string>

// Speeds the panda accepts (kbps). Anything else is rejected, never rounded.
inline std::optional<uint16_t> parse_can_speed_kbps(const std::string &s) {
  // plain decimal digits only: no sign, whitespace, trailing junk or leading zeros
  if (s.empty() || s.size() > 4 || s[0] == '0') return std::nullopt;
  unsigned v = 0;
  for (char c : s) {
    if (c < '0' || c > '9') return std::nullopt;
    v = v * 10 + (c - '0');
  }
  switch (v) {
    case 10: case 20: case 50: case 100: case 125: case 250: case 500: case 1000:
      return static_cast<uint16_t>(v);
    default:
      return std::nullopt;
  }
}

// desired: parsed param (nullopt = param absent/invalid -> never touch the bus)
// current_kbps: can_health.can_speed read back from the panda (kbps)
inline bool can_speed_needs_fix(std::optional<uint16_t> desired, uint16_t current_kbps) {
  return desired.has_value() && *desired != current_kbps;
}
