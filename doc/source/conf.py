# Configuration file for the Sphinx documentation builder.
#
# For the full list of built-in configuration values, see the documentation:
# https://www.sphinx-doc.org/en/master/usage/configuration.html
import os
import sys

sys.path.insert(0, os.path.abspath('../..'))

# AVL's log handler stamps every log record with the simulation time, which cocotb
# cannot provide outside a simulator (Sphinx itself emits log records). Report time 0.
import cocotb.simtime  # noqa: E402
import cocotb.utils  # noqa: E402

cocotb.simtime.get_sim_time = cocotb.utils.get_sim_time = lambda *args, **kwargs: 0

# The DFI page includes the bridge's profiles, rendered from avl_lpddr._dfi.DFI_PROFILES
sys.path.insert(0, os.path.abspath('../tools'))
import dfi_profiles  # noqa: E402

with open(dfi_profiles.OUT, 'w') as _f:
    _f.write(dfi_profiles.render())

# -- Project information -----------------------------------------------------

project = 'avl-lpddr'
copyright = '2026, apheleia'
author = 'apheleia'
release = '0.1.0'

# -- General configuration ---------------------------------------------------

extensions = [
    'sphinx.ext.autodoc',
    'sphinx.ext.viewcode',
    'sphinx.ext.graphviz',
    'sphinx.ext.inheritance_diagram',
    'sphinxcontrib.wavedrom',
]

# Render wavedrom diagrams to SVG at build time (no JavaScript in the pages).
render_using_wavedrompy = True
wavedrom_html_jsinline = False

templates_path = ['_templates']
exclude_patterns = []

autodoc_default_options = {
    'members': True,
    'member-order': 'bysource',
    'special-members': '__init__',
    'private-members': True,
    'undoc-members': True,
    'exclude-members': '__weakref__'
}

autodoc_typehints = "description"

# -- Options for HTML output -------------------------------------------------

graphviz_output_format = 'svg'
html_theme = 'sphinx_rtd_theme'

master_doc = 'index'


def skip_private_members(app, what, name, obj, skip, options):
    # Skip members that start with a single underscore, but not dunder methods
    if name.startswith('_') and not name.startswith('__'):
        return True
    return skip


def setup(app):
    app.connect("autodoc-skip-member", skip_private_members)
