/* Portable test. No ESP-IDF headers needed. */
#include <assert.h>
#include "../main/jp1.h"

static uint64_t levels, visited;
static int sample(int pin)
{
    assert(pin >= 0 && pin < 55);
    uint64_t bit = UINT64_C(1) << pin;
    assert(!(visited & bit));
    visited |= bit;
    return !!(levels & bit);
}

int main(void)
{
#if defined(CONFIG_P4_GROVE_UART) && !defined(CONFIG_P4_GROVE_CN2)
    const int pins[] = {28,29,32,33,49,50,51,52};
    const int contacts[] = {21,14,19,8,13,11,9,7};
#else
    const int pins[] = {28,29,30,31,32,33,49,50,51,52};
    const int contacts[] = {21,14,12,10,19,8,13,11,9,7};
#endif
    uint64_t allowed = 0;
    assert(JP1_COUNT == sizeof pins / sizeof pins[0]);
    for (size_t i = 0; i < JP1_COUNT; ++i) {
        allowed |= UINT64_C(1) << pins[i];
        int found = 0;
        for (size_t j = 0; j < JP1_COUNT; ++j)
            found += jp1_inputs[j].contact == contacts[i] && jp1_inputs[j].gpio == pins[i];
        assert(found == 1);
    }
    assert(jp1_mask() == allowed);
    for (unsigned pattern = 0; pattern < (1u << JP1_COUNT); ++pattern) {
        levels = visited = 0;
        for (size_t i = 0; i < JP1_COUNT; ++i)
            if (pattern & (1u << i)) levels |= UINT64_C(1) << pins[i];
        assert(jp1_sample(sample) == levels);
        assert(visited == allowed);
    }
    return 0;
}
