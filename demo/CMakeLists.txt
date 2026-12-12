add_executable(frametune-demo main.cpp)
target_compile_features(frametune-demo PRIVATE cxx_std_17)
target_link_libraries(frametune-demo PRIVATE
    Qt6::Quick
    Threads::Threads
    FrameTune::Rtg
)
target_compile_options(frametune-demo PRIVATE -Wall -Wextra)
