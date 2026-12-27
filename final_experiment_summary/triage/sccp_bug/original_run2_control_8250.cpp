#include <iostream>

template<typename T, typename U>
auto multiply_range(T start, T end, U initial) {
    auto result = initial;
    for (auto i = start; i <= end; ++i) result *= i;
    return result;
}

constexpr unsigned long long bitwise_not(unsigned long long value) {
    return ~value + 1;
}

template<typename T, typename U>
auto set_bits(T start, T end, U initial) {
    for (auto i = start; i < end; ++i) initial |= 1 << i;
    return initial;
}

template<typename T, typename U>
auto clear_bits(T start, T end, U initial) {
    for (auto i = start; i < end; ++i) initial &= ~(1 << i);
    return initial;
}

template<typename T, typename U>
auto shift_bits(T start, T end, U initial) {
    for (auto i = start; i < end; ++i) initial ^= 1 << (i * 4);
    return initial;
}

constexpr unsigned long long mask_high_bits(int n) {
    if (n > 32) return 0xFFFFFFFFFFFFFFFFULL >> (64 - n % 32);
    else return 1ULL << n;
}

template<typename T, typename U>
auto double_value(T start, T end, U initial) {
    for (auto i = start; i < end; ++i) initial <<= 1;
    return initial;
}

unsigned long long compute_impl(int n) {
    switch (n % 8) {
        case 0: return multiply_range(1, 32, 1ULL);
        case 1: return bitwise_not(0ULL);
        case 2: return set_bits(0, 32, 0ULL);
        case 3: return clear_bits(0, 16, 0xFFFFFFFFFFFFFFFFULL);
        case 4: return shift_bits(0, 8, 0ULL);
        case 5: return mask_high_bits(n);
        case 6: return double_value(0, 8, 1ULL);
        case 7: return (n > 32) ? mask_high_bits(n) : (1ULL << n);
    }
    return 0;
}

int main() {
    std::cout << "Result for n=0: " << compute_impl(0) << "\n";
    std::cout << "Result for n=1: " << compute_impl(1) << "\n";
    std::cout << "Result for n=2: " << compute_impl(2) << "\n";
    std::cout << "Result for n=3: " << compute_impl(3) << "\n";
    std::cout << "Result for n=4: " << compute_impl(4) << "\n";
    std::cout << "Result for n=5: " << compute_impl(5) << "\n";
    std::cout << "Result for n=6: " << compute_impl(6) << "\n";
    std::cout << "Result for n=7: " << compute_impl(7) << "\n";
    return 0;
}
