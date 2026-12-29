"""Run discovered unittest suites in parallel without sharing process globals."""

from concurrent.futures import ProcessPoolExecutor
from io import StringIO
from itertools import batched
import os
import sys
import time
import unittest


class ParallelLoader(unittest.TestLoader):
    def loadTestsFromModule(self, module, *, pattern=None):
        suite = super().loadTestsFromModule(module, pattern=pattern)
        # Keep module fixtures and custom suites together. Only split classes with repeatable fixtures.
        if any(hasattr(module, hook) for hook in ("setUpModule", "tearDownModule", "load_tests")):
            return self.suiteClass([suite])
        if size := getattr(module, "PARALLEL_BATCH_SIZE", None):
            return self.suiteClass(self.suiteClass(batch) for group in suite for batch in batched(group, size))
        return suite


def run_suite(suite):
    output = StringIO()
    result = unittest.TextTestRunner(stream=output, verbosity=2).run(suite)
    return output.getvalue(), result.testsRun, len(result.skipped), result.wasSuccessful()


def main():
    start = time.monotonic()
    discovered = ParallelLoader().discover("tests", top_level_dir=".")
    suites = [suite for module in discovered for suite in module if suite.countTestCases()]
    total = skipped = 0
    success = bool(suites)
    with ProcessPoolExecutor(max_workers=min(16, os.process_cpu_count() or 1)) as pool:
        # Import failures and module skips may contain dynamically created, unpicklable test cases.
        jobs = [pool.submit(run_suite, suite) if isinstance(suite, unittest.TestSuite) else None for suite in suites]
        for suite, job in zip(suites, jobs, strict=True):
            output, count, skips, passed = job.result() if job else run_suite(suite)
            sys.stderr.write(output)
            total += count
            skipped += skips
            success = success and passed
    print(f"Ran {total} tests in {time.monotonic() - start:.3f}s", file=sys.stderr)
    print(f"{'OK' if success else 'FAILED'} (skipped={skipped})", file=sys.stderr)
    return 0 if success else 1


if __name__ == "__main__":
    if sys.argv[1:]:
        # Preserve unittest discovery options such as -k and --failfast for focused runs.
        unittest.main(module=None, argv=[sys.argv[0], "discover", "-s", "tests", "-t", ".", "-v", *sys.argv[1:]])
    sys.exit(main())
