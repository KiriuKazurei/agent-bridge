cmake_minimum_required(VERSION 3.24)
project(ConductorDesktop VERSION 0.2.2 LANGUAGES CXX)
set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
find_package(Qt6 6.8 REQUIRED COMPONENTS Widgets Concurrent Svg)
find_program(CARGO_EXECUTABLE cargo REQUIRED)
set(RUST_OUTPUT "${CMAKE_BINARY_DIR}/cargo")
if(WIN32)
  set(RUST_LIBRARY "${RUST_OUTPUT}/release/conductor_desktop_runtime.lib")
else()
  set(RUST_LIBRARY "${RUST_OUTPUT}/release/libconductor_desktop_runtime.a")
endif()
add_custom_command(OUTPUT "${RUST_LIBRARY}"
  COMMAND "${CARGO_EXECUTABLE}" build --release --offline --locked --manifest-path "${CMAKE_CURRENT_SOURCE_DIR}/Cargo.toml" --target-dir "${RUST_OUTPUT}"
  DEPENDS Cargo.toml Cargo.lock src/lib.rs VERBATIM)
add_custom_target(desktop_runtime_build DEPENDS "${RUST_LIBRARY}")
add_library(desktop_runtime STATIC IMPORTED)
set_target_properties(desktop_runtime PROPERTIES IMPORTED_LOCATION "${RUST_LIBRARY}")
add_dependencies(desktop_runtime desktop_runtime_build)
qt_add_executable(ConductorDesktop WIN32 qt/main.cpp qt/workbench.cpp qt/workbench.h qt/theme.h qt/elidedlabel.h qt/sessioncombobox.h qt/windowchrome.cpp qt/windowchrome.h qt/migrationview.cpp qt/migrationview.h qt/connectionview.cpp qt/connectionview.h qt/routingview.h qt/mcpview.cpp qt/mcpview.h qt/pluginview.h qt/launcher.h qt/toast.h qt/overviewviews.h qt/diagnosticsview.h qt/approvalview.h)
qt_add_resources(ConductorDesktop "icons" PREFIX "/" BASE "qt" FILES
  qt/icons/appstore.svg qt/icons/api.svg qt/icons/cluster.svg qt/icons/profile.svg qt/icons/apartment.svg qt/icons/safety-certificate.svg
  qt/icons/setting.svg qt/icons/menu-fold.svg qt/icons/menu-unfold.svg
  qt/icons/swap.svg qt/icons/clock-circle.svg qt/icons/check-circle.svg
  qt/icons/brands/openai.svg qt/icons/brands/cursor.svg qt/icons/brands/claude-color.svg qt/icons/brands/dsh.svg qt/icons/brands/antigravity.svg)
target_link_libraries(ConductorDesktop PRIVATE desktop_runtime Qt6::Widgets Qt6::Concurrent Qt6::Svg)
if(MSVC)
  target_compile_options(ConductorDesktop PRIVATE /utf-8 /W4)
  target_link_libraries(ConductorDesktop PRIVATE ws2_32 bcrypt userenv ntdll advapi32 dwmapi)
endif()

target_compile_definitions(ConductorDesktop PRIVATE CONDUCTOR_VERSION="${PROJECT_VERSION}")
