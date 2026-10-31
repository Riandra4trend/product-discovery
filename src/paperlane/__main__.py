"""``python -m paperlane``: same CLI as the ``paperlane`` script, for systems that block unsigned
launcher executables (for example Windows Smart App Control)."""

from paperlane.cli import app

app(prog_name="paperlane")
