#include <cstdlib>
#include <cstring>

#include "hakios-metal/a6xx.hpp"
#include "test.hpp"

// HAKIOS_METAL_TEST_CHIP=a630: every test against the A630's tables (a6xx::kChipA630) instead of the A635's, the fake
// GPU answering as the OnePlus 6T's kernel does. Tests that check an A635 number by value are expected to fail there;
// a630_test.cpp's run under either and set the chip themselves.
int main(int argc, char** argv) {
    const char* chip = getenv("HAKIOS_METAL_TEST_CHIP");
    if (chip != nullptr && strcmp(chip, "a630") == 0) {
        hakios::metal::a6xx::setActiveChip(hakios::metal::a6xx::kChipA630);
        std::printf("(the A630's tables)\n");
    }
    int ran = 0;
    for (const test::Case& c : test::cases()) {
        if (argc > 1 && strstr(c.name, argv[1]) == nullptr) {
            continue;
        }
        int before = test::failures();
        c.run();
        std::printf("%s %s\n", test::failures() == before ? "ok  " : "FAIL", c.name);
        ran++;
    }
    std::printf("%d tests, %d failed checks\n", ran, test::failures());
    return test::failures() == 0 ? 0 : 1;
}
