# Test media mount point

`deploy/compose.test.yml` mounts `OPENSPAN03_BENCH_DIR` (real camera clips) and
`OPENSPAN03_BENCH_DERIVED_DIR` (re-encodes made from them) read-only into the test
containers. When they are not set (CI), this empty directory is mounted instead and the
camera source tests fall back to a small generated picture. No media goes in here.
