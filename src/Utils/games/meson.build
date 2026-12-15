py.install_sources(
  '__init__.py',
  'vortex_adapter.py',
  'install_rules.py',
  'conflict_blacklist.py',
  'custom_definitions.py',
  'routing_rules.py',
  'rdr2_routing.py',
  'rdr2_load_order.py',
  'discovery.py',
  'installations.py',
  'instances.py',
  'frameworks.py',
  'quick_configure.py',
  'registry.py',
  'workshop.py',
  subdir: 'Utils/games',
)

# Declarative manifests recorded from Vortex extensions by the build-time
# shim (tools/vortex-shim). Installed as data; vortex_adapter.py searches
# share/amethyst/vortex_manifests when the source-tree copy is absent.
# install_subdir (not fs.glob, unavailable in the pinned Meson) installs
# every current and future manifest without maintaining a file list.
install_subdir(
  'vortex_manifests',
  install_dir: get_option('datadir') / 'amethyst',
)
