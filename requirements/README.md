# Django requirements

Pinned Python dependencies for the Django app, compiled with pip-tools. Lambda dependencies are separate. See `config/aws/lambda/requirements/README.md`.

| File | Contains | Installed by |
|---|---|---|
| `base.in` | Packages the app needs everywhere | Included by local and production |
| `local.in` | Dev and test tools (pytest, pylint, black) | Local Docker image, CI |
| `production.in` | Production-only packages | Heroku |

Edit the `.in` files, never the `.txt` files. Commit both together.

## Updating dependencies

```
inv pip-compile                                       # compile without changing existing pins
inv pip-compile --package pikepdf                     # upgrade one package to its latest version
inv pip-compile --package pillow==13.0.0              # set one package to an exact version
inv pip-compile --package "cffi --upgrade-package pikepdf"   # upgrade several in one run
inv pip-compile --upgrade                             # upgrade everything
```

Run `inv build` afterwards so the containers pick up the new versions.


## Checking for vulnerabilities

```
inv pip-audit
```

Audits `base.txt`, `local.txt` and `production.txt`. Each file is audited even if an earlier one has findings, so read the whole output.
Fix a finding with `inv pip-compile --package <name>==<fixed version>`, then rerun the audit.


## Things to know

- The task only accepts one `--package`. For several packages, chain `--upgrade-package` inside one quoted string, as shown above.
- Don't pass `>=` or `<` on the command line. The task runs inside `sh -c`, so the shell treats them as redirects. Put floors and caps in the `.in` file instead.
- Prefer floors (`>=`) over exact pins (`==`) in `.in` files. The `.txt` files already pin exact versions, and exact pins in `.in` block future upgrades.
- Leave a comment next to any cap (`<`) explaining why, so it can be lifted later.
- pip-compile keeps existing pins where it can. If an upgrade doesn't move a package, check whether another pin is holding it back (for example, grpcio-status needed protobuf upgraded with it), and add that package with `--upgrade-package`.
- The compile runs inside the Django image, so the Python version in that image decides what resolves. After a Python upgrade, rebuild the image and recompile.


