#!/bin/sh
# Native-only, isolated output. Does not build/install a userland image or use a device.
set -eu
cd "$(dirname "$0")/.."
out=out/host-source-lease${SAN:+-$SAN}
mkdir -p "$out"
# submission_barrier.cpp includes the production c_api.cpp for transport injection.
# CXXFLAGS/SAN are optional, e.g. CXX=clang++ SAN=address sh tests/submission-barrier.sh
${CXX:-c++} -std=c++17 -O1 -g -Wall -Wextra -Werror -pthread -Iinclude \
    ${CXXFLAGS:-} ${SAN:+-fsanitize=$SAN -fno-omit-frame-pointer} \
    src/pm4.cpp src/gpu.cpp src/command.cpp src/compute.cpp src/texture.cpp \
    src/render.cpp src/link.cpp src/compiler.cpp src/metallib.cpp src/fake_gpu.cpp \
    tests/submission_barrier.cpp tests/c_api_test.cpp tests/main.cpp -o "$out/tests"
"$out/tests" "${1:-submission_barrier}"
