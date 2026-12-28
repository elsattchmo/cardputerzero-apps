cmake_minimum_required(VERSION 3.16)
include(${CMAKE_CURRENT_SOURCE_DIR}/../linkprobe/cmake/appversion.cmake)
project(jumpbox VERSION ${APP_VER} LANGUAGES C)
add_compile_definitions(APP_VERSION="${APP_VER}")   # --version and the on-screen version

# JB_BACKEND: "sdl" = desktop simulator, "fbdev" = CardputerZero device.
set(JB_BACKEND "sdl" CACHE STRING "Display backend: sdl or fbdev")
option(JB_TESTS "Build unit tests" ON)

set(CMAKE_C_STANDARD 11)
set(CMAKE_C_STANDARD_REQUIRED ON)
add_compile_options(-Wall -Wextra)

# Shared code is compiled from the sibling apps' trees (not copied)
set(LP ${CMAKE_CURRENT_SOURCE_DIR}/../linkprobe/src)
set(LN ${CMAKE_CURRENT_SOURCE_DIR}/../lanprobe/src)

set(JB_NET ${LP}/net/link.c ${LP}/net/ping.c ${LP}/net/ipinfo.c)   # wired link, gateway pings, DHCP gateway
add_library(jbcore STATIC ${LN}/lan/config.c ${LN}/lan/netctl.c src/common/ctl.c src/common/settings.c src/common/state.c
    src/daemon/plans.c src/daemon/guard.c src/daemon/fwswitch.c src/daemon/jbd.c src/daemon/links.c src/daemon/uplink.c src/daemon/pin.c src/common/plugin.c ${JB_NET})
# no ${LN} here: lanprobe's app.h would shadow ours; own headers use relative includes
target_include_directories(jbcore PUBLIC ${LP})
target_link_libraries(jbcore PUBLIC ${CMAKE_DL_LIBS})   # add-ons (plugin.c)
target_compile_definitions(jbcore PRIVATE JB_ALLOW_TAILSCALE)   # netctl may run tailscale (JumpBox only)

set(APPS ${CMAKE_CURRENT_SOURCE_DIR}/..)
include_directories(${APPS} ${LP})
set(CYD_VIEWS ${APPS}/cydscreen/app/views.c ${APPS}/cydscreen/app/appsock.c)   # the CYD tab: the CYD+ app's views
set(SCREEN_SRC src/screen/main.c src/screen/conn.c src/screen/app.c src/screen/ui.c src/screen/align.c src/screen/sim.c src/screen/setup.c src/screen/devctl.c src/common/power.c third_party/qrcodegen.c
    ${LP}/ui/gfx.c ${CYD_VIEWS})
if(JB_BACKEND STREQUAL "sdl")
    find_package(PkgConfig REQUIRED)
    pkg_check_modules(SDL2 REQUIRED sdl2)
    add_executable(jumpbox ${SCREEN_SRC} ${LP}/platform/plat_sdl.c)
    target_include_directories(jumpbox PRIVATE ${SDL2_INCLUDE_DIRS})
    target_link_libraries(jumpbox PRIVATE jbcore ${SDL2_LIBRARIES})
elseif(JB_BACKEND STREQUAL "fbdev")
    add_executable(jumpbox ${SCREEN_SRC} ${LP}/platform/plat_fbdev.c)
    target_link_libraries(jumpbox PRIVATE jbcore)
else()
    message(FATAL_ERROR "JB_BACKEND must be sdl or fbdev")
endif()

add_executable(jumpboxd src/daemon/main.c)
target_link_libraries(jumpboxd PRIVATE jbcore)
# add-ons (plugin.h) call the executables' own functions (fw_put, gfx_text...): exported (-rdynamic), resolved at dlopen
set_target_properties(jumpbox jumpboxd PROPERTIES ENABLE_EXPORTS ON)

# ---- install layout: screen app = APPLaunch package layout, daemon = system service ----
install(TARGETS jumpbox DESTINATION share/APPLaunch/bin)
install(TARGETS jumpboxd DESTINATION sbin)
install(FILES packaging/jumpbox.desktop DESTINATION share/APPLaunch/applications)
install(FILES packaging/jumpbox.png DESTINATION share/APPLaunch/share/images)
install(FILES packaging/jumpboxd.service packaging/cp0-guard.service packaging/cp0-sftp.service
    packaging/jumpbox-names.service packaging/jumpbox-names.path DESTINATION lib/systemd/system)
install(FILES packaging/cp0-sftp.conf DESTINATION share/jumpbox)
install(PROGRAMS packaging/jumpbox-fw DESTINATION sbin)
install(FILES packaging/50-jumpbox.rules DESTINATION share/polkit-1/rules.d)

if(JB_TESTS AND NOT CMAKE_CROSSCOMPILING)
    enable_testing()
    add_test(NAME version COMMAND jumpbox --version)
    set_tests_properties(version PROPERTIES ENVIRONMENT JB_PLUGIN_DIR=${CMAKE_BINARY_DIR}/no-plugins)   # none here
    set_tests_properties(version PROPERTIES PASS_REGULAR_EXPRESSION "^jumpbox ${APP_VER}
")   # app-builder.json = binary
    add_test(NAME docs COMMAND bash ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_docs.sh)   # README, licences, version, store
    add_executable(test_ctl tests/test_ctl.c src/common/ctl.c src/daemon/guard.c src/daemon/fwswitch.c)
    add_test(NAME ctl COMMAND test_ctl)
    add_executable(test_settings tests/test_settings.c src/common/settings.c src/common/state.c ${LN}/lan/config.c)
    add_test(NAME settings COMMAND test_settings)
    add_executable(test_plans tests/test_plans.c src/daemon/plans.c ${LN}/lan/netctl.c ${LN}/lan/config.c)
    target_compile_definitions(test_plans PRIVATE LAN_TESTS)   # netctl's dry-run failure hook
    add_test(NAME plans COMMAND test_plans)
    add_executable(test_guard tests/test_guard.c src/daemon/guard.c src/daemon/fwswitch.c src/daemon/plans.c ${LN}/lan/netctl.c ${LN}/lan/config.c)
    add_test(NAME guard COMMAND test_guard)
    add_executable(test_daemon tests/test_daemon.c src/daemon/jbd.c src/daemon/links.c src/daemon/uplink.c src/daemon/plans.c src/daemon/guard.c src/daemon/fwswitch.c src/daemon/pin.c src/common/ctl.c
        src/common/settings.c src/common/state.c ${LN}/lan/netctl.c ${LN}/lan/config.c ${JB_NET})
    target_include_directories(test_daemon PRIVATE ${LP})
    target_compile_definitions(test_daemon PRIVATE JB_TESTS LAN_TESTS JB_ALLOW_TAILSCALE)
    add_test(NAME daemon COMMAND test_daemon)
    add_executable(test_links tests/test_links.c src/daemon/links.c src/daemon/uplink.c src/common/ctl.c src/daemon/guard.c src/daemon/fwswitch.c ${LP}/net/ipinfo.c)
    target_include_directories(test_links PRIVATE ${LP})
    target_compile_definitions(test_links PRIVATE FIXTURES="${CMAKE_CURRENT_SOURCE_DIR}/tests/fixtures")
    add_test(NAME links COMMAND test_links)
    add_executable(test_uplink tests/test_uplink.c src/daemon/uplink.c)
    add_test(NAME uplink COMMAND test_uplink)
    add_executable(test_screen tests/test_screen.c src/screen/conn.c src/screen/app.c src/screen/ui.c src/screen/align.c src/screen/sim.c src/screen/setup.c src/screen/devctl.c src/common/power.c
        third_party/qrcodegen.c ${LP}/ui/gfx.c ${CYD_VIEWS})
    target_link_libraries(test_screen PRIVATE jbcore)
    add_test(NAME screen COMMAND test_screen)
    add_executable(test_align tests/test_align.c src/screen/conn.c src/screen/app.c src/screen/ui.c src/screen/align.c src/screen/sim.c src/screen/setup.c src/screen/devctl.c src/common/power.c
        third_party/qrcodegen.c ${LP}/ui/gfx.c ${CYD_VIEWS})
    target_link_libraries(test_align PRIVATE jbcore)
    add_test(NAME align COMMAND test_align)
    add_executable(test_devctl tests/test_devctl.c src/screen/conn.c src/screen/app.c src/screen/ui.c src/screen/align.c src/screen/sim.c src/screen/setup.c src/screen/devctl.c src/common/power.c
        third_party/qrcodegen.c ${LP}/ui/gfx.c ${CYD_VIEWS})
    target_link_libraries(test_devctl PRIVATE jbcore)
    add_test(NAME devctl COMMAND test_devctl)
    add_executable(test_keys ${LP}/platform/tests/test_keys.c)   # includes plat_fbdev.c: the evdev key mapping
    add_test(NAME keys COMMAND test_keys)
    add_executable(test_plugin tests/test_plugin.c src/screen/conn.c src/screen/app.c src/screen/ui.c src/screen/align.c src/screen/sim.c src/screen/setup.c src/screen/devctl.c
        src/common/power.c third_party/qrcodegen.c ${LP}/ui/gfx.c ${CYD_VIEWS})
    target_link_libraries(test_plugin PRIVATE jbcore)
    set_target_properties(test_plugin PROPERTIES ENABLE_EXPORTS ON)
    # the demo add-on four ways: as is, for another ABI or version, without jb_plugin_init (fixtures/plugin_demo.c)
    foreach(v demo demo_abi demo_ver demo_noinit)
        add_library(plugin_${v} MODULE tests/fixtures/plugin_demo.c)
        set_target_properties(plugin_${v} PROPERTIES PREFIX "" LIBRARY_OUTPUT_DIRECTORY ${CMAKE_BINARY_DIR}/fixtures
                              C_VISIBILITY_PRESET hidden)
        target_link_options(plugin_${v} PRIVATE -Wl,--no-undefined)   # it needs nothing from the host but host->
        add_dependencies(test_plugin plugin_${v})
    endforeach()
    target_compile_definitions(plugin_demo_abi PRIVATE DEMO_OTHER_ABI)
    target_compile_definitions(plugin_demo_noinit PRIVATE DEMO_NO_INIT)
    target_compile_definitions(plugin_demo_ver PRIVATE DEMO_OTHER_VERSION)
    target_compile_definitions(test_plugin PRIVATE DEMO_SO="${CMAKE_BINARY_DIR}/fixtures/plugin_demo.so"
        DEMO_ABI_SO="${CMAKE_BINARY_DIR}/fixtures/plugin_demo_abi.so"
        DEMO_VER_SO="${CMAKE_BINARY_DIR}/fixtures/plugin_demo_ver.so" DEMO_NOINIT_SO="${CMAKE_BINARY_DIR}/fixtures/plugin_demo_noinit.so")
    add_test(NAME plugin COMMAND test_plugin)
endif()

# private add-ons: built (with their tests) only where their sources are; the public tree has none
if(EXISTS ${CMAKE_CURRENT_SOURCE_DIR}/src/private)
    add_subdirectory(src/private)
endif()
