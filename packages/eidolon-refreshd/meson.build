project('eidolon-refreshd', 'c', version: '0.1', default_options: ['warning_level=3', 'werror=true', 'c_std=c11'])

policy = static_library('eidolonpolicy', 'daemon/policy.c')
test('policy', executable('test_policy', 'tests/test_policy.c', link_with: policy))

if get_option('daemon')
  wayland_client = dependency('wayland-client')
  libsystemd = dependency('libsystemd', version: '>= 252')
  scanner = find_program(dependency('wayland-scanner', native: true).get_variable('wayland_scanner'))
  wp_dir = dependency('wayland-protocols').get_variable('pkgdatadir')
  wlr_dir = get_option('wlr_protocols_dir')
  if wlr_dir == ''
    wlr_dir = dependency('wlr-protocols').get_variable('pkgdatadir')
  endif
  xmls = {
    'ext-idle-notify-v1': wp_dir / 'staging/ext-idle-notify/ext-idle-notify-v1.xml',
    'wlr-output-management-unstable-v1': wlr_dir / 'unstable/wlr-output-management-unstable-v1.xml',
  }
  proto_src = []
  foreach name, xml : xmls
    proto_src += custom_target(name + '-header', input: xml, output: name + '-client-protocol.h',
                               command: [scanner, 'client-header', '@INPUT@', '@OUTPUT@'])
    proto_src += custom_target(name + '-code', input: xml, output: name + '-protocol.c',
                               command: [scanner, 'private-code', '@INPUT@', '@OUTPUT@'])
  endforeach
  executable('eidolon-refreshd', 'daemon/main.c', proto_src, link_with: policy,
             dependencies: [wayland_client, libsystemd], install: true,
             c_args: ['-D_GNU_SOURCE'])
  install_data('eidolon-refreshd.service', install_dir: get_option('prefix') / 'lib/systemd/user')
endif
