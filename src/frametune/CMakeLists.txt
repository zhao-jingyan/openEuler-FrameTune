cmake_minimum_required(VERSION 3.21)
if(CMAKE_SOURCE_DIR STREQUAL CMAKE_CURRENT_SOURCE_DIR)
    project(FrameTuneRtg LANGUAGES CXX)
endif()

add_library(frametune_rtg
    backend/linux_rtg.cpp
)
add_library(FrameTune::Rtg ALIAS frametune_rtg)
target_include_directories(frametune_rtg
    PUBLIC
        ${CMAKE_CURRENT_SOURCE_DIR}/include
)
target_compile_features(frametune_rtg PUBLIC cxx_std_17)
target_compile_options(frametune_rtg PRIVATE -Wall -Wextra -Wpedantic)

add_executable(frametune-rtg-probe
    ../../tools/rtg_probe.cpp
)
target_compile_features(frametune-rtg-probe PRIVATE cxx_std_17)
target_compile_options(frametune-rtg-probe PRIVATE -Wall -Wextra -Wpedantic)
target_link_libraries(frametune-rtg-probe PRIVATE FrameTune::Rtg)
