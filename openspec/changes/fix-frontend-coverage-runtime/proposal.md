# Fix frontend coverage JSX runtime

`make frontend-test` fails across component suites with `TypeError: jsxDEV is not a function` when coverage is run without an explicit environment. The same tests pass without coverage, and a focused coverage run succeeds with `NODE_ENV=development`.

Make the checked-in coverage command select the development JSX runtime itself so the standard Make target and direct `bun run test:coverage` no longer depend on a caller-supplied variable.
