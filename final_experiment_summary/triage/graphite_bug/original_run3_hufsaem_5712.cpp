// huf-options: -funroll-loops -floop-nest-optimize -Og
#include <iostream>
#include <cstdio>

void example(int n, int m, double *a, double *b) {
    for (int i = 0; i < n; ++i) {
        for (int j = 0; j < m; ++j) {
            a[i * m + j] += b[j];
        }
    }
}

double aggregate(int n, int m, double *a, double *b) {
    double sum = 0.0;
    for (int i = 0; i < n; ++i) {
        for (int j = 0; j < m; ++j) {
            sum += a[i * m + j];
        }
    }
    return sum;
}

void transform(int n, int m, double *a, double *b) {
    example(n, m, a, b);
    aggregate(n, m, a, b);
}

int main() {
    const int test_cases[] = {-1, 0, 1, 2, 3, 4, 5}; // Add more values as needed
    double total_sum = 0.0;

    for (auto n : test_cases) {
        for (auto m : test_cases) {
            if (n >= 0 && m >= 0) { // Ensure non-negative dimensions to avoid undefined behavior
                double *a = new double[n * m];
                double *b = new double[m];
                
                // Initialize arrays with some values for demonstration purposes
                for (int i = 0; i < n; ++i) {
                    for (int j = 0; j < m; ++j) {
                        a[i * m + j] = static_cast<double>(i * m + j); // Example values for a
                        b[j] = static_cast<double>(j); // Example values for b
                    }
                }
                
                transform(n, m, a, b);
                total_sum += aggregate(n, m, a, b);
                
                delete[] a;
                delete[] b;
            }
        }
    }
    
    std::cout << "Total Sum: " << total_sum << std::endl;
    return 0;
}
