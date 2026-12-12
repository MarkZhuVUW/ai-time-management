# Access service

Account, billing, metering, gateway and deployment modules. Keep identities, keys, customer records, hosts and acceptance evidence private. Deployment requires explicit configuration and preserves infrastructure cost guards.

```sh
PYTHONPATH=tools/vpn python -m unittest discover -s tools/vpn/tests -v
cd tools/vpn
npm install --ignore-scripts --no-audit --no-fund
npm run test:browser
```

CI covers unit, browser and gateway checks. Production jobs require a private repository and their existing deployment guards.
