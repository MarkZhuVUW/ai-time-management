# NZ/Australia Financial Freedom calculator

Cash Flow retains signed, bank-identified monthly IBKR deposits and withdrawals, excluding other brokerage and retirement transfers; missing records are not presented as zero. Reports are cached only in memory and requested on the Cash Flow tab, not the asset roadmap. Legacy saved goal metadata remains backward compatible and is not used.

Four user-facing tabs: Goals (default), Financial Freedom, actual Cash Flow, and Parameters. The one retained Yan Yun theme has no launch animation or theme switch. The selected calendar-year-end origin defines year zero; the working years and retirement years form one continuous simulation for each route. The roadmap compares actual year-end net assets with the selected route's nominal target, independently of inflation display.

The existing owner-only Oracle Python service hosts a small SQLite plan document in its persistent, private state directory. The browser is a read cache and retains explicitly pending offline changes. A fresh no-store server revision is checked on open, foreground, reconnection and every 30 seconds while visible. A verified local snapshot sends its known revision: an exact match returns only the revision plus unchanged marker without loading the SQLite JSON document; a mismatch, unverified or missing cache returns the full snapshot. Valid edits automatically save to the database after a short input debounce; the retry control appears only when sync is unavailable. The first Parameters group displays the calendar year of retirement and monthly non-housing spending; the saved work-years schema remains unchanged. The initial empty database can migrate existing browser settings; on a revision conflict the owner chooses which version to keep. New actuals are stored as a nominal amount and the configured base currency; legacy numeric records are unambiguously NZD. Existing records retain their original currency and amount when base/display currency changes; comparisons use the current verified reference rate without inflation. The current-year card compares the year-end target with the latest recorded actual at or before that year, explicitly dates older records, and never substitutes a forecast. Existing private Akahu expense data is not part of the plan.

```sh
node --test tools/wealth-calculator/calculator.test.mjs tools/wealth-calculator/plan.test.mjs tools/wealth-calculator/sensitivity.unit.test.mjs
python -m unittest discover -s tools/wealth-calculator/akahu-service -p 'test_*.py'
```

See TESTING.md for browser coverage. No exported settings, account data, or production credentials in version control.

现金流：当月已入账净消费（含未分类支出、扣除退款，不含投资、转账、房贷和所得税）超过年度地税/保险/维修预算 ÷ 12 + 每月非住房生活费时，现金流顶部显示红色提醒。现有私有 Akahu 服务每 30 分钟检查一次，仅在配置专用私密频道的 WEALTH_BUDGET_DISCORD_URL 后，每自然月最多发送一条无金额和交易明细的 Discord 提醒；未配置时红色页面提醒仍正常，其他应用频道绝不作为备用；账户同步不完整或预算/必要汇率缺失时不推送。无需新增云资源。
