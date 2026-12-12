cmake_minimum_required(VERSION 3.21)
project(FrameTune VERSION 1.0.0 LANGUAGES CXX)

if(NOT CMAKE_SYSTEM_NAME STREQUAL "Linux")
    message(FATAL_ERROR "FrameTune demo 需要 Linux 的 /proc 和 CLOCK_MONOTONIC")
endif()

find_package(Qt6 6.4 REQUIRED COMPONENTS Quick)
find_package(Threads REQUIRED)
add_subdirectory(src/frametune)
add_subdirectory(demo)
