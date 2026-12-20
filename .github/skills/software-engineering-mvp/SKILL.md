---
name: software-engineering-mvp
description: Apply pragmatic MVP-focused engineering principles and a test-first, low-risk implementation workflow to software changes.
---

# Software Engineering MVP

## 1. Engineering Principles

- Follow MVP (Minimum Viable Product).
- Follow KISS (Keep It Simple, Stupid).
- Follow YAGNI (You Aren't Gonna Need It).
- Follow SOLID principles.
- Avoid unnecessary abstractions and overengineering.
- Minimize unnecessary dependencies.
- Prefer maintainable, modular, and testable code.
- Minimize changes to existing functionality.

## 2. Development Workflow

- Review the existing architecture before implementation.
- Audit existing functionality before introducing changes.
- Identify the root cause rather than treating symptoms.
- Implement the smallest effective solution.
- Preserve existing functionality and backward compatibility.
- Review all affected components and dependencies.
- Verify implementation against the original requirements.

## 3. Testing Pyramid

Follow the testing pyramid:

- Unit Tests: approximately 70%.
- Integration / Component Tests: approximately 20%.
- End-to-End Tests: approximately 10%.

Prioritize tests in the following order:

1. Unit tests.
2. Component tests.
3. Integration tests.
4. End-to-end tests.
5. Production acceptance tests.

Run inexpensive tests before expensive tests.
Mock external services where appropriate.
Do not rely exclusively on end-to-end testing.

## 4. Existing Test Protection

- Avoid modifying existing test cases whenever possible.
- Review all affected test cases after every code change.
- Fix all failing test cases.
- Add regression tests for every confirmed bug.
- Do not delete valid tests to make CI pass.
- Do not weaken existing assertions.
- Do not skip failing tests.
- Do not reduce test coverage to bypass quality gates.
- Preserve critical security and user-flow tests.
- Remove redundant tests only when their coverage is preserved.

## 5. Test Coverage

- Maintain at least 90% test coverage across projects.
- Respect stricter project-specific coverage thresholds.
- Where a 95% threshold is configured, maintain at least
  95% line, branch, and function coverage.
- Cover critical business logic, edge cases,
  failure scenarios, and security boundaries.

## 6. CI/CD

- Follow CI/CD best practices.
- Minimize pipeline execution time and resource consumption.
- Avoid unnecessary workflow executions.
- Use change detection for monorepo projects.
- Run low-cost validation before expensive validation.
- Separate independent project pipelines where appropriate.
- Automatically deploy only after required checks pass.
- Investigate and resolve all relevant CI failures.

Recommended pipeline:

```text
Change Detection
    -> Build / Static Validation
    -> Unit Tests
    -> Component Tests
    -> Integration Tests
    -> End-to-End Tests
    -> Release Validation
    -> Deployment
    -> Production Verification
```

## 7. Security

- Review security implications of every relevant change.
- Protect credentials, secrets, and sensitive user data.
- Verify authentication and authorization boundaries.
- Prevent unauthorized access to production resources.
- Review external dependencies and permissions.
- Do not expose sensitive information in logs or repositories.

## 8. Definition of Done

A task is not complete until:

- All requirements are implemented.
- The root cause is resolved.
- Existing functionality is preserved.
- Affected test cases are reviewed.
- All required regression tests pass.
- All required unit tests pass.
- All required component tests pass.
- All required integration tests pass.
- All required E2E tests pass.
- All required CI checks pass.
- Production behavior is verified when applicable.
