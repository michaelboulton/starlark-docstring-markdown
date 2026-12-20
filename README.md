# starlark-docstring-markdown

A Python module and CLI that walks a Python package/directory and outputs a Markdown file from all docstrings in the
package.

This project is a fork of [python-docstring-markdown](https://github.com/criccomini/python-docstring-markdown) that
looks for [Starlark](https://github.com/bazelbuild/starlark) files (in particular, starlark files used
by [Tavern](https://github.com/taverntesting/tavern)) instead of Python.

## Example

```starlark
def _time_sleep(seconds):
    """Sleep for specified seconds.

    Args:
        seconds: Number of seconds to sleep (can be float)

    Example:
        time.sleep(0.5)  # Sleep for 500ms
    """
    __time_sleep(seconds)


time = struct(sleep=_time_sleep)
"""Time utilities for delays and timing operations.

Available methods:
    sleep(seconds): Pause execution for given seconds

Example:
    load("@tavern_helpers.star", "time")

    for i in range(0, 3):
        resp = run_stage("poll", continue_on_fail=True)
        if not resp.failed:
            break
        time.sleep(1)  # Wait 1 second before retry
"""
```

Results in:

```markdown
<span id="starlark-tavern_helpers-time"></span>
### 🆂 time

Time utilities for delays and timing operations\.

Available methods:
    sleep\(seconds\): Pause execution for given seconds

**Examples:**

\`\`\`python
load("@tavern_helpers.star", "time")

for i in range(0, 3):
    resp = run_stage("poll", continue_on_fail=True)
    if not resp.failed:
        break
    time.sleep(1)  # Wait 1 second before retry
\`\`\`

**Methods:**

<span id="starlark-tavern_helpers-time-sleep"></span>
#### 🅵 starlark\.tavern\_helpers\.time\.sleep

\`\`\`python
def sleep(seconds):
\`\`\`

Sleep for specified seconds\.

**Parameters:**

- **seconds**: Number of seconds to sleep \(can be float\)

**Examples:**

\`\`\`python
time.sleep(0.5)  # Sleep for 500ms
\`\`\`
```