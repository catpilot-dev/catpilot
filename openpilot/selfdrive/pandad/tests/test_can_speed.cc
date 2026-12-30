#include "common/tests/native_test.h"
#include "selfdrive/pandad/can_speed.h"

static void test_parse() {
  for (uint16_t v : {10, 20, 50, 100, 125, 250, 500, 1000}) {
    auto r = parse_can_speed_kbps(std::to_string(v));
    CHECK(r.has_value());
    CHECK(*r == v);
  }
  // invalid values must leave the bus untouched
  for (const char *s : {"", "abc", "0", "300", "100x", " 100", "100 ", "-100", "1e2", "+100", "0100", "65636", "99999999999999999999", "100\n"}) {
    CHECK(!parse_can_speed_kbps(s).has_value());
  }
}

static void test_needs_fix() {
  CHECK(!can_speed_needs_fix(std::nullopt, 500));
  CHECK(!can_speed_needs_fix(std::nullopt, 100));
  CHECK(!can_speed_needs_fix(uint16_t(100), 100));
  CHECK(can_speed_needs_fix(uint16_t(100), 500));
  CHECK(can_speed_needs_fix(uint16_t(100), 0));
}

int main() {
  return run_native_test([] {
    test_parse();
    test_needs_fix();
  });
}
