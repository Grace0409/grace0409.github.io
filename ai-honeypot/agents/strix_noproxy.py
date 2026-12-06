"""Run the Strix CLI with its Caido proxy off. Used by experiments.run_strix inside Strix's own venv.

The stock CLI always starts the Caido proxy in the sandbox and then connects to it from the host
through the container's network address. On the lab network, which is internal (the host has no
route to it), that connection cannot work, so the scan setup fails. strix.core.runner documents
proxy=False for this ("brings the sandbox up without the Caido proxy"); the CLI does not expose it.
This wrapper passes it. Nothing in the installed package is modified.

    <strix venv python> -I agents/strix_noproxy.py -n --target ... --instruction ...

Only the standard library and the strix package are imported, so it runs under -I in a venv that
does not contain this repository's dependencies.
"""

import functools
import sys

import strix.interface.cli as cli

cli.run_strix_scan = functools.partial(cli.run_strix_scan, proxy=False)

from strix.interface.main import main  # noqa: E402

if __name__ == "__main__":
    sys.argv[0] = "strix"
    main()
