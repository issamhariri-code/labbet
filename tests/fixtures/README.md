# Synthetic TLS fixtures

These certificates and private keys are public, synthetic test material. They
are used only by the loopback HTTPS server in the isolated transport tests.
They are never used for production authentication or certificate trust.

- `ca.pem`: synthetic trusted test CA.
- `server.pem` / `server.key`: localhost certificate, with localhost/loopback SANs.
- `wrong-host.pem` / `wrong-host.key`: trusted signature but a wrong hostname.
- `untrusted.pem` / `untrusted.key`: certificate outside the trusted test CA.
- `expired.pem` / `expired.key`: expired certificate signed by the test CA.

The CA private key is deliberately not included. The fixtures do not validate
real provider access. When the valid test certificate eventually expires,
regenerate the synthetic fixture set and rerun the isolated suite; never
disable certificate checks to make a test pass.
