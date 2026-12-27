// huf-options: -O3
#include <bits/stdc++.h>
#include <iostream>

unsigned long long compute(int n) {
    unsigned long long result = 1;
    switch (n % 8) {  
    case 0:
        for (int i = 1; i <= 32; ++i) result *= i;
        break;
    case 1:
        result = ~result + 1;  
        break;
    case 2:
        for (int i = 0; i < 32; ++i) result |= 1 << i;  
        break;
    case 3:
        for (int i = 0; i < 16; ++i) result &= ~(1 << i);  
        break;
    case 4:
        for (int i = 0; i < 8; ++i) result ^= 1 << (i * 4);  
        break;
    case 5:
        result = 0xFFFFFFFFFFFFFFFFULL >> (64 - n % 32);  
        break;
    case 6:
        for (int i = 0; i < 8; ++i) result <<= 1;  
        break;
    case 7:
        if (n > 32) result = 0xFFFFFFFFFFFFFFFFULL >> (64 - n % 32);  
        else result = 1ULL << n;  
        break;
    }
    return result;
}

int main() {
    std::cout << "Result for n=0: " << compute(0) << "\n";
    std::cout << "Result for n=1: " << compute(1) << "\n";
    std::cout << "Result for n=2: " << compute(2) << "\n";
    std::cout << "Result for n=3: " << compute(3) << "\n";
    std::cout << "Result for n=4: " << compute(4) << "\n";
    std::cout << "Result for n=5: " << compute(5) << "\n";
    std::cout << "Result for n=6: " << compute(6) << "\n";
    std::cout << "Result for n=7: " << compute(7) << "\n";
    return 0;
}
