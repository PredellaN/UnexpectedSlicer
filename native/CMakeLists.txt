cmake_minimum_required(VERSION 3.16)
project(unexpectedslicer_slic3r LANGUAGES C CXX)

set(PRUSASLICER_SRC "${CMAKE_CURRENT_SOURCE_DIR}/../deps/PrusaSlicer" CACHE PATH "Path to PrusaSlicer source tree")
if(NOT EXISTS "${PRUSASLICER_SRC}/CMakeLists.txt")
    message(FATAL_ERROR "PrusaSlicer source not found at ${PRUSASLICER_SRC}. Run scripts/build_libslic3r.sh or pass -DPRUSASLICER_SRC=...")
endif()

# Headless libslic3r-only configuration
set(SLIC3R_GUI OFF CACHE BOOL "" FORCE)
set(SLIC3R_ENABLE_FORMAT_STEP OFF CACHE BOOL "" FORCE)
set(SLIC3R_BUILD_TESTS OFF CACHE BOOL "" FORCE)
set(SLIC3R_BUILD_SANDBOXES OFF CACHE BOOL "" FORCE)
set(SLIC3R_PCH OFF CACHE BOOL "" FORCE)
set(SLIC3R_STATIC ON CACHE BOOL "" FORCE)
set(SLIC3R_FHS OFF CACHE BOOL "" FORCE)
set(CMAKE_POSITION_INDEPENDENT_CODE ON CACHE BOOL "" FORCE)

add_subdirectory("${PRUSASLICER_SRC}" "${CMAKE_CURRENT_BINARY_DIR}/prusaslicer" EXCLUDE_FROM_ALL)

add_library(unexpectedslicer_slic3r SHARED
    libslic3r_bridge.cpp
)

target_compile_features(unexpectedslicer_slic3r PRIVATE cxx_std_17)
target_compile_definitions(unexpectedslicer_slic3r PRIVATE US_BRIDGE_EXPORTS)
target_include_directories(unexpectedslicer_slic3r
    PUBLIC "${CMAKE_CURRENT_SOURCE_DIR}"
    PRIVATE
        "${PRUSASLICER_SRC}/src"
        "${CMAKE_CURRENT_BINARY_DIR}/prusaslicer/src"
)

target_link_libraries(unexpectedslicer_slic3r PRIVATE
    libslic3r
    libcereal
    slic3r-arrange-wrapper
    libseqarrange
)

if(UNIX AND NOT APPLE)
    find_package(Threads REQUIRED)
    target_link_libraries(unexpectedslicer_slic3r PRIVATE ${CMAKE_DL_LIBS} Threads::Threads)
    # Avoid leaking symbols from static dependencies inside the .so
    target_link_options(unexpectedslicer_slic3r PRIVATE "-Wl,--exclude-libs,ALL")
elseif(APPLE)
    target_link_libraries(unexpectedslicer_slic3r PRIVATE "-liconv" "-framework IOKit" "-framework CoreFoundation")
endif()

set_target_properties(unexpectedslicer_slic3r PROPERTIES
    C_VISIBILITY_PRESET hidden
    CXX_VISIBILITY_PRESET hidden
    VISIBILITY_INLINES_HIDDEN ON
)
