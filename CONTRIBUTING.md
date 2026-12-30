# Contributing

## Setup

Each folder is its own project. Work in the one you are changing.

| Folder | Setup | Checks |
| --- | --- | --- |
| `express/` | `npm install` | `npm run check` |
| `fastapi/` | `python3 -m venv .venv` and `.venv/bin/pip install -e '.[dev]'` | `ruff check .`, `ruff format --check .` and `mypy receiver` |
| `gin/` | none, Go downloads modules | `gofmt -l .`, `go vet ./...` and `go build ./...` |
| `dashboard/` | `npm install` | `npm run check` and `npm run build` |

Run `python scripts/lint_prose.py` from the repository root as well.

Do not write a `whsec_` signing secret as one literal, even a fake one: secret scanning flags it. Build it at run time with `fake_whsec` from `tests/fake_secret.py`. `tests/test_no_secret_literals.py` fails if a tracked file holds one.

## Running the tests

The black-box tests in `tests/` start each receiver as a subprocess and run the same cases against all three. They cover the webhook route, the alert outbox, the attention list, the refused deliveries, the commands and the scripts in `scripts/`. Install the receivers first: `npm install` in `express/`, the FastAPI virtual environment from the table above, and Go for `gin/`. Then run these commands from the repository root:

```bash
python -m pip install -r tests/requirements.txt
python -m pytest tests -q
```

Set `STACK` to `express`, `fastapi` or `gin` to run one stack only:

```bash
STACK=gin python -m pytest tests -q
```

The dashboard has its own tests. Run them in `dashboard/`:

```bash
cd dashboard
npm test
```

CI runs all of these.

## The shared behavior

The three receivers must behave the same way. A change to the HTTP contract, the SQLite schema, the message projection rules, the alert texts or the refusal codes belongs in all three, and the dashboard must keep working with each of them. That includes the alert outbox (`express/src/outbox.ts`, `fastapi/receiver/outbox.py`, `gin/internal/outbox/outbox.go`) and the refused deliveries list (`express/src/refused.ts`, `fastapi/receiver/refused.py`, `gin/internal/refused/refused.go`). Add or change the case in `tests/` so that it runs against every stack. If the change alters what a user sees, update `README.md`, `docs/troubleshooting.md` or `docs/use-cases.md` as well. Say in the pull request how you checked each receiver.

The prose check fails on dashes, stock marketing words, "not just X but Y" phrasing, placeholder names and bold-label bullets. Add `lint-prose: ignore` to a line that has to stay as it is.

## Pull requests

- Make one change per pull request.
- Explain why the change is needed, not only what it does.
- Keep the existing style: typed code, no comments unless they are needed, and plain wording in docs and UI text.

## Reporting security issues

Open a private security advisory on GitHub. Do not file a public issue that contains credentials or phone numbers.
