cmake_minimum_required(VERSION 3.24)
project(praxis_fulcrum LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
# fulcrum_core is a static library linked into a Python extension module.
set(CMAKE_POSITION_INDEPENDENT_CODE ON)

# Fulcrum's core library, pinned to the commit tagged v1.0.0. Only fulcrum_core is built:
# no tests, demos, benchmarks or broker adapter. Set FETCHCONTENT_SOURCE_DIR_FULCRUM to a
# local checkout to build against it instead.
include(FetchContent)
set(FULCRUM_BUILD_TESTS OFF CACHE BOOL "" FORCE)
set(FULCRUM_BUILD_DEMO OFF CACHE BOOL "" FORCE)
set(FULCRUM_BUILD_BENCH OFF CACHE BOOL "" FORCE)
set(FULCRUM_BUILD_BROKER OFF CACHE BOOL "" FORCE)
set(FULCRUM_ENABLE_SANITIZERS OFF CACHE BOOL "" FORCE)
FetchContent_Declare(
    fulcrum
    GIT_REPOSITORY https://github.com/panda-aditya/fulcrum.git
    GIT_TAG 97be6377b5b3fa93e04742b1a3fa501d9ab95d3b # v1.0.0
    GIT_SHALLOW FALSE
    EXCLUDE_FROM_ALL
)
FetchContent_MakeAvailable(fulcrum)

find_package(Python 3.12 REQUIRED COMPONENTS Interpreter Development.Module)
find_package(pybind11 CONFIG REQUIRED)

pybind11_add_module(_fulcrum fulcrum_py.cpp lob_py.cpp)
target_link_libraries(_fulcrum PRIVATE fulcrum_core)
target_compile_definitions(_fulcrum PRIVATE FULCRUM_COMMIT="97be6377b5b3fa93e04742b1a3fa501d9ab95d3b")

install(TARGETS _fulcrum LIBRARY DESTINATION praxis)
