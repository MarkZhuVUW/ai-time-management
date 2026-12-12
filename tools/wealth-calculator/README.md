# NZ/Australia wealth calculator

Compare housing, investment and retirement scenarios. Personal inputs begin empty and stay in browser storage unless exported. Public tests use synthetic values.

```sh
node --test tools/wealth-calculator/calculator.test.mjs tools/wealth-calculator/sensitivity.unit.test.mjs
node --test tools/wealth-calculator/sensitivity.integration.test.mjs tools/wealth-calculator/offline.test.mjs
```

See TESTING.md for browser coverage. Assumptions and tax limitations are displayed in the application. Do not commit exported settings or actual household data.
