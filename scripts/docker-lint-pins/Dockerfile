# The Docker lint images, read by .github/actions/docker-lint-pins/action.yml, by repo_gate.py, and by scripts/docker_lint.py.
# It is never built, and is a Dockerfile only so Dependabot's docker ecosystem bumps each tag and its digest.
FROM ghcr.io/editorconfig-checker/editorconfig-checker:4.1.0@sha256:497e2ac9684b4e4655b354931d2564b41444be894ec3b657e3df6e4d1fb69fe5 AS editorconfig-checker
FROM rhysd/actionlint:1.7.12@sha256:b1934ee5f1c509618f2508e6eb47ee0d3520686341fec936f3b79331f9315667 AS actionlint
FROM davidanson/markdownlint-cli2:v0.25.0@sha256:b08223e17462fa15145e5ec429cd965cda4f9bc006ead6cd4dacc7de1a4edb06 AS markdownlint
FROM ghcr.io/streetsidesoftware/cspell:10.7.0@sha256:59721fd9ce449a8f4cd176f9f14751c99fd474d70af187c97c39216cc81068d5 AS cspell
FROM mirror.gcr.io/koalaman/shellcheck:v0.12.0@sha256:58f379f5dc85dd049c9795f66706745f7cf9c8638f5149f4a5b87c0d42de4149 AS shellcheck
FROM mirror.gcr.io/mvdan/shfmt:v3.15.0@sha256:4c931dbe323812524e4ca7bd8d845eca0733067ad89123d518d2a4aa5c886a25 AS shfmt
FROM mcr.microsoft.com/powershell:7.5-ubuntu-24.04@sha256:042240d57ec9e47e511033b92625a8d95875ee5860af3015992c248b58a8be81 AS powershell
