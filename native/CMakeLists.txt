cmake_minimum_required(VERSION 3.20)
project(pallet_rt_core LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)
set(CMAKE_POSITION_INDEPENDENT_CODE ON)

option(ENABLE_SANITIZERS "Build tests with ASan and UBSan" OFF)
option(BUILD_RT_CORE "Build rt-core and probe when pylon is available" ON)

find_package(OpenCV 4 REQUIRED COMPONENTS core imgproc imgcodecs)
find_package(yaml-cpp REQUIRED)
find_package(nlohmann_json REQUIRED)
find_package(GTest REQUIRED)
find_package(Threads REQUIRED)
find_package(pylon QUIET CONFIG PATHS /opt/pylon/share/pylon/cmake)

add_library(pallet_core STATIC
    src/config.cpp
    src/preprocess.cpp
    src/detect.cpp
    src/geometry.cpp
    src/decision.cpp
    src/camera_settings.cpp
    src/shm.cpp
)
target_include_directories(pallet_core PUBLIC include)
target_link_libraries(pallet_core
    PUBLIC
        opencv_core opencv_imgproc opencv_imgcodecs
        yaml-cpp
        nlohmann_json::nlohmann_json
)

if(ENABLE_SANITIZERS)
    target_compile_options(pallet_core PUBLIC -fsanitize=address,undefined -fno-omit-frame-pointer -g)
    target_link_options(pallet_core PUBLIC -fsanitize=address,undefined)
endif()

if(BUILD_RT_CORE AND pylon_FOUND)
    add_executable(rt_core
        src/rt_core.cpp
        src/camera.cpp
        src/watchdog.cpp
        src/log_writer.cpp
    )
    target_link_libraries(rt_core PRIVATE
        pallet_core
        pylon::pylon
        Threads::Threads
    )

    add_executable(probe
        src/probe.cpp
        src/camera.cpp
    )
    target_link_libraries(probe PRIVATE
        pallet_core
        pylon::pylon
        Threads::Threads
    )
else()
    message(STATUS "pylon SDK not found: rt_core and probe targets are skipped")
endif()

enable_testing()
add_executable(native_tests
    tests/geometry_test.cpp
    tests/decision_test.cpp
    tests/contract_test.cpp
    tests/camera_settings_test.cpp
)
target_link_libraries(native_tests PRIVATE
    pallet_core
    GTest::gtest_main
    Threads::Threads
)
if(ENABLE_SANITIZERS)
    target_compile_options(native_tests PRIVATE -fsanitize=address,undefined -fno-omit-frame-pointer -g)
    target_link_options(native_tests PRIVATE -fsanitize=address,undefined)
endif()
include(GoogleTest)
gtest_discover_tests(native_tests)
