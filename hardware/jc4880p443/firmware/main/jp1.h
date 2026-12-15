/* JP1 bench inputs. Keep the connector number beside the SoC number.
 * Leave GPIO34 out until strap behaviour is confirmed for this silicon. */
#pragma once
#include <stdint.h>
#include <stddef.h>

static const struct { uint8_t contact, gpio; } jp1_inputs[] = {
    {7,52}, {8,33}, {9,51},
#if !defined(CONFIG_P4_GROVE_UART) || defined(CONFIG_P4_GROVE_CN2)
    {10,31}, {11,50}, {12,30},
#else
    {11,50},
#endif
    {13,49}, {14,29}, {19,32}, {21,28}
};
#define JP1_COUNT (sizeof jp1_inputs / sizeof jp1_inputs[0])

static inline uint64_t jp1_mask(void)
{
    uint64_t mask = 0;
    for (size_t i = 0; i < JP1_COUNT; ++i)
        mask |= UINT64_C(1) << jp1_inputs[i].gpio;
    return mask;
}

static inline uint64_t jp1_sample(int (*read_pin)(int))
{
    uint64_t high = 0;
    for (size_t i = 0; i < JP1_COUNT; ++i) {
        int pin = jp1_inputs[i].gpio;
        if (read_pin(pin)) high |= UINT64_C(1) << pin;
    }
    return high;
}
