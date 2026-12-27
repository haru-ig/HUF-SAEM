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

void transform(int n, int m, double *a, double *b) {
    example(n, m, a, b);
}

double aggregate_sum(int n, int m, double *a) {
    double sum = 0.0;
    for (int i = 0; i < n; ++i) {
        for (int j = 0; j < m; ++j) {
            sum += a[i * m + j];
        }
    }
    return sum;
}

bool check_condition(double value, int threshold) {
    return value > static_cast<double>(threshold);
}

int main() {
    const int test_cases[] = {-1, 0, 1, 2, 3, 4, 5}; // Add more values as needed
    double *a = nullptr;
    double *b = nullptr;
    double sum = 0.0;
    
    for (auto n : test_cases) {
        for (auto m : test_cases) {
            if (n >= 0 && m >= 0) { // Ensure non-negative dimensions to avoid undefined behavior
                a = new double[n * m];
                b = new double[m];
                
                // Initialize arrays with some values for demonstration purposes
                for (int i = 0; i < n; ++i) {
                    for (int j = 0; j < m; ++j) {
                        a[i * m + j] = 0.0;
                        b[j] = static_cast<double>(j); // Example values for b
                    }
                }
                
                transform(n, m, a, b);
                sum += aggregate_sum(n, m, a);
                
                delete[] a;
                delete[] b;
            }
        }
    }
    
    // Print the total sum after all transformations and checks
    std::cout << "Total Sum: " << sum << std::endl;
    
    return 0;
}
