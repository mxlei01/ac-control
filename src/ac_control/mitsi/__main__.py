"""`python -m ac_control.mitsi <serial port>`: log what the indoor unit sends, as the original `mitsi.py` does."""

import sys

from ac_control.mitsi.mitsi import main

sys.exit(main())
