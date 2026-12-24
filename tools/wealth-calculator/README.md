# NZ/Australia Financial Freedom calculator

Three user-facing tabs: Financial Freedom (default), Parameters, and actual Cash Flow. The one retained Yan Yun theme has no launch animation or theme switch. The selected calendar-year-end origin defines year zero; the working years and retirement years form one continuous simulation for each route. The roadmap compares actual year-end net assets with the selected route's nominal target, independently of inflation display.

The existing owner-only Oracle Python service hosts a small SQLite plan document in its persistent, private state directory. The browser is a read cache and retains explicitly pending offline changes. A fresh no-store server revision is checked on open, foreground, reconnection and every 30 seconds while visible. Valid edits autosave, with an explicit Save to Database action. The initial empty database can migrate existing browser settings; on a revision conflict the owner chooses which version to keep. Actuals are stored as nominal NZD, converted once from the selected display currency. Existing private Akahu expense data is not part of the plan.

```sh
node --test tools/wealth-calculator/calculator.test.mjs tools/wealth-calculator/plan.test.mjs tools/wealth-calculator/sensitivity.unit.test.mjs
python -m unittest discover -s tools/wealth-calculator/akahu-service -p 'test_*.py'
```

See TESTING.md for browser coverage. No exported settings, account data, or production credentials in version control.
