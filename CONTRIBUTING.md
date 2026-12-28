# Contributing

Use Python 3.11 or later. Keep the apps standard-library-only and the front
ends usable without a build step. Use synthetic values in examples and tests,
and keep tests independent of live services.

Run the checks from the repository root:

```sh
python3 -m unittest discover -s tests
python3 -m compileall -q .
python3 tools/check_private.py
```

Describe the behavior that changed and how you checked it. Report security
issues using the [security policy](SECURITY.md).
