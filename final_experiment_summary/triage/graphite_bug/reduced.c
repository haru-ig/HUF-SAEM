__attribute__((noipa)) double f(int n, int m, double *a) {
  double s = 0.0;
  for (int i = 0; i < n; ++i)
    for (int j = 0; j < m; ++j)
      s += a[i * m + j];
  return s;
}
__attribute__((noipa)) void clobber(double x) { (void)x; }
int main(void) {
  double a[4] = {1,1,1,1};
  clobber(42.0);
  if (f(2, 0, a) != 0.0) __builtin_abort();
  return 0;
}
