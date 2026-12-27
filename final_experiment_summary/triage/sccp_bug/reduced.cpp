#include <cstdio>
__attribute__((noipa)) unsigned long long f() {
  unsigned long long r = 1;
  for (int i = 0; i < 32; ++i) r |= 1 << i;
  return r;
}
int main() { printf("%llx\n", f()); }
