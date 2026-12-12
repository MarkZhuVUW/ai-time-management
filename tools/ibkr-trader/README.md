# Brokerage dashboard

Configure your own account, gateway, identity policy and deployment settings outside Git. Never commit reports, sessions, account identifiers, live balances or credentials.

From this directory:
```sh
python -m pip install -r requirements-test.txt
python -m coverage run --branch --source=rad -m unittest discover -s tests -v
npm run test:coverage
python -m unittest discover -s deploy/tests -v
```

CI additionally covers both browser engines, Java gateway bridge, OCI guards, packaging and network boundaries. Trading and production deployment require separate explicit configuration and acceptance.
