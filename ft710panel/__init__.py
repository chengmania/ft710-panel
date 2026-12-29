"""Native Linux front panel for the Yaesu FT-710 (GPL-3.0-or-later)."""
import os

# The sums here are small. Without this, numpy keeps every processor core busy with them.
for _v in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_v, "1")
