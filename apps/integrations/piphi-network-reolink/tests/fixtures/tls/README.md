# Public TLS fixture, not a credential

This deliberately published, self-signed test identity is used only by an
ephemeral loopback server. Never use it for a camera, account, production listener
or host trust store. Tests optionally trust its certificate in their own process
to distinguish successful hostname verification from untrusted/wrong-host errors.
The certificate is valid from January 2020 until January 2036, avoiding clock
skew around fixture generation. Regenerate the fixture before its expiry.

Generated offline with OpenSSL: EC prime256v1 key, subject `CN=camera.lan`,
SAN `DNS:camera.lan`, critical `basicConstraints=CA:TRUE`; validity set explicitly
with `openssl x509 -signkey ... -not_before 20200101000000Z
-not_after 20360101000000Z`.
