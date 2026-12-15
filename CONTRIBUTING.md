<!--
SPDX-FileCopyrightText: 2026 OpenRail Association AISBL
SPDX-License-Identifier: Apache-2.0
-->

# Contributing to Calendar Orga

Thank you for your interest in this project. Contributions are welcome. Feel free to open an issue with questions or reporting ideas and bugs, or open pull requests to contribute code.

We are committed to fostering a welcoming, respectful, and harassment-free environment. Be kind! See the [Code of Conduct](./CODE_OF_CONDUCT.md).

Security issues must not be reported in public issues, see [SECURITY.md](./SECURITY.md).

## Development setup

Starting development is as easy as installing Python [uv](https://docs.astral.sh/uv/) and running `uv sync` once. Run the checks with `mise run test-all` (ruff, ty, REUSE and pytest), and fix formatting with `mise run fix-all`. [AGENTS.md](./AGENTS.md) describes the layout of the code and the conventions in detail, the README how to run the app.

## Vendored Trix editor

The rich-text editor for the event description is [Trix](https://github.com/basecamp/trix) (MIT, 37signals), vendored in `calendarorga/static/vendor/trix/`. The wanted version is in the `VERSION` file there. Renovate bumps that file. A bump fails `tests/test_vendor.py` until you run `mise run update-trix` on the PR branch, which downloads the matching `trix.umd.min.js` and `trix.css` from the npm registry. Commit the result, and try the editor in a browser before merging: the toolbar is configured in `static/description-editor.js`, and the Content Security Policy in `app.py` has to keep allowing it (see AGENTS.md).

## Commit messages

This project follows the [**Conventional Commits**](https://www.conventionalcommits.org/) specification for commit messages. This is critical to support proper automation of the release process and changelog generation.

## Pull requests

When contributing to this project, please open a pull request with a clear description of the changes you have made. The **title of your pull request** should follow the conventional commit format (e.g., `feat: add new feature`, `fix: correct a bug`, etc.).

Pull requests are merged with **Squash and merge**, so the PR title becomes the commit message. Both the PR title and the merge method are required for a proper release process (see below).

## Release process

This project uses [release-please](https://github.com/googleapis/release-please) to automate the release process. It creates a pull request with the version bump and changelog updates whenever a commit is pushed to the default branch. The version bump is determined by the conventional commit messages since the last release. Once the release pull request is merged, a new release is published on GitHub and the package on PyPI.

The relevant configuration can be found in `.github/workflows/release-please.yaml`, `release-please-config.json` and `.release-please-manifest.json`.

## Contribution workflow

1. Fork the repository.
2. Create a new branch for your feature or bug fix: `git checkout -b feature-or-fix-name`
3. Make your changes and commit them following the Conventional Commits format. Add tests for new behaviour.
4. Make sure `mise run test-all` passes.
5. Push your changes to your forked repository: `git push origin feature-or-fix-name`
6. Open a pull request on the main repository with a title following the conventional commit format.

It is assumed that you contribute under the [main license](LICENSE) of the project and own all the rights to the content you submit.
