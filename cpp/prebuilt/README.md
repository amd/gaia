# Prebuilt OpenSSL for gaiacpp

`openssl.json` pins the static OpenSSL a gaiacpp build links, one SHA-256 per
vcpkg triplet. A pinned triplet is downloaded from the named `deps-openssl-*`
release and checked against its pin; a triplet with no pin is compiled from
source in the build. A pinned archive that is missing or does not match fails
the build. It never falls back to a source build.

An empty file (`"triplets": {}`) means every platform compiles OpenSSL itself.

## Updating OpenSSL

OpenSSL no longer follows the runner's vcpkg once it is pinned, so a security
release needs these steps:

1. Dispatch **Prebuilt OpenSSL (gaiacpp)** (`build_openssl_prebuilt.yml`) on
   `main` with `release_tag` set to `deps-openssl-<openssl version>-<build number>`,
   for example `deps-openssl-3.5.0-1`. It builds all three platforms from
   source with no cache and publishes the archives as that release.
2. Copy the pins from the run's summary into `openssl.json` and open a pull
   request. Its "Agent Binaries (C++)" check builds and smoke-tests gaiacpp
   against the new archives on every platform.

A published archive is never replaced: a rebuild takes the next build number.
To go back to compiling from source, empty `"triplets"`.
