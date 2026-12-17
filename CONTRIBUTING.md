# Contribution guidelines

Contributing to this project should be as easy and transparent as possible, whether it's:

- Reporting a bug
- Discussing the current state of the code
- Submitting a fix
- Proposing new features

## Github is used for everything

Github is used to host code, to track issues and feature requests, as well as accept pull requests.

Pull requests are the best way to propose changes to the codebase.

1. Fork the repo and create your branch from `main`.
2. If you've changed something, update the documentation (README, `services.yaml`).
3. Make sure your code passes the pre-commit checks (flake8, mypy, end-of-file and whitespace fixers). See [Pre-commit](#pre-commit).
4. Test your contribution.
5. Open the pull request. CI runs pre-commit, the test suite, hassfest and HACS validation.

## Any contributions you make will be under the MIT Software License

In short, when you submit code changes, your submissions are understood to be under the same [MIT License](http://choosealicense.com/licenses/mit/) that covers the project. Feel free to contact the maintainers if that's a concern.

## Report bugs using Github's [issues](../../issues)

GitHub issues are used to track public bugs.
Report a bug by [opening a new issue](../../issues/new/choose); it's that easy!

## Write bug reports with detail, background, and sample code

**Great Bug Reports** tend to have:

- A quick summary and/or background
- Steps to reproduce
  - Be specific!
  - Give sample code if you can.
- What you expected would happen
- What actually happens
- Notes (possibly including why you think this might be happening, or stuff you tried that didn't work)

People _love_ thorough bug reports. I'm not even kidding.

## Use a Consistent Coding Style

Use the `pre-commit` settings in this repository (see [Pre-commit](#pre-commit)).
flake8 runs with a maximum line length of 88, and mypy checks types.

## Test your code modification

This custom component is based on [integration_blueprint template](https://github.com/custom-components/integration_blueprint).

It comes with development environment in a container, easy to launch
if you use Visual Studio Code. With this container you will have a stand alone
Home Assistant instance running and already configured with the included
[`.devcontainer/configuration.yaml`](./.devcontainer/configuration.yaml)
file.

You should also verify that existing [tests](./tests) are still working
and you are encouraged to add new ones.
You can run the tests using the following commands from the root folder:

```bash
# Create a virtual environment
python3 -m venv venv
source venv/bin/activate
# Install requirements
pip install -r requirements_test.txt
# Run tests and get a summary of successes/failures and code coverage
pytest --durations=10 --cov-report term-missing --cov=custom_components.zeekr_ev tests
```

The test suite needs Linux or macOS (Home Assistant imports `fcntl`, which
Windows doesn't have). On Windows, use WSL or the dev container, or rely on CI.

If any of the tests fail, make the necessary changes to the tests as part of
your changes to the integration.

### The Zeekr Trips page

The page and card live in `custom_components/zeekr_ev/www/zeekr-trips-card.js`
and are registered by the integration on startup, so they aren't covered by the
Python tests. Check changes in a real Home Assistant page, not a standalone
HTML file: Home Assistant renders panels and cards inside shadow roots, so
styling that works on a plain page can break there. `node --check` catches
syntax errors.

## Releases

Each version is a date (`YYYYMMDD`) in `custom_components/zeekr_ev/manifest.json`.
When a change to that file lands on `main`, a GitHub Action creates the
`v<version>` release, and the Marketplace offers it as an update.

Several changes can be in flight at once, so check the version is still free
right before merging:

```bash
git fetch origin main --tags
git show origin/main:custom_components/zeekr_ev/manifest.json | grep version
git rev-parse -q --verify refs/tags/v<version> && echo taken
```

If the tag already exists, the merge lands on `main` but **no release is
created**, so the change never reaches the Marketplace. Bump to the next free
number instead. Docs-only changes don't need a version bump.

## Pre-commit

You can use the [pre-commit](https://pre-commit.com/) settings included in the
repository to have code style and linting checks.

With `pre-commit` tool already installed,
activate the settings of the repository:

```console
$ pre-commit install
```

Now the pre-commit tests will be done every time you commit.

You can run the tests on all repository file with the command:

```console
$ pre-commit run --all-files
```

## Licence

By contributing, you agree that your contributions will be licensed under its MIT License.
