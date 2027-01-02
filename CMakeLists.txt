cmake_minimum_required(VERSION 3.20)
project(marble_kernel_builds LANGUAGES NONE)

if(NOT Python3_EXECUTABLE)
  foreach(_venv "${CMAKE_CURRENT_SOURCE_DIR}/.venv/bin/python" "${CMAKE_CURRENT_SOURCE_DIR}/../.venv/bin/python")
    if(EXISTS "${_venv}")
      set(Python3_EXECUTABLE "${_venv}" CACHE FILEPATH "Python3 interpreter" FORCE)
      break()
    endif()
  endforeach()
endif()
find_package(Python3 REQUIRED COMPONENTS Interpreter)

set(SCRIPTS_DIR "${CMAKE_CURRENT_SOURCE_DIR}/scripts")
set(KERNEL_NAME "" CACHE STRING "Override LOCALVERSION suffix")
set(BRANCH "" CACHE STRING "Override kernel/modules git branch for images build")
set(JOBS "" CACHE STRING "Override parallel make jobs (default: auto)")
option(FETCH "Fetch latest kernel commits before building" OFF)
option(NO_NOTIFY "Disable Telegram notifications" OFF)

set(COMMON_ARGS "")
if(KERNEL_NAME)
  list(APPEND COMMON_ARGS --name "${KERNEL_NAME}")
endif()
if(BRANCH)
  list(APPEND COMMON_ARGS --branch "${BRANCH}")
endif()
if(JOBS)
  list(APPEND COMMON_ARGS --jobs "${JOBS}")
endif()
if(FETCH)
  list(APPEND COMMON_ARGS --fetch)
endif()
if(NO_NOTIFY)
  list(APPEND COMMON_ARGS --no-notify)
endif()

add_custom_target(ksu
  COMMAND "${Python3_EXECUTABLE}" "${SCRIPTS_DIR}/cli.py" ${COMMON_ARGS}
  WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}"
  USES_TERMINAL
)

add_custom_target(noksu
  COMMAND "${Python3_EXECUTABLE}" "${SCRIPTS_DIR}/cli.py" --no-ksu ${COMMON_ARGS}
  WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}"
  USES_TERMINAL
)

add_custom_target(images-ksu
  COMMAND "${Python3_EXECUTABLE}" "${SCRIPTS_DIR}/cli.py" --images ${COMMON_ARGS}
  WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}"
  USES_TERMINAL
)

add_custom_target(images
  COMMAND "${Python3_EXECUTABLE}" "${SCRIPTS_DIR}/cli.py" --images --no-ksu ${COMMON_ARGS}
  WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}"
  USES_TERMINAL
)

add_custom_target(sync
  COMMAND "${Python3_EXECUTABLE}" "${SCRIPTS_DIR}/cli.py" --sync ${COMMON_ARGS}
  WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}"
  USES_TERMINAL
)

add_custom_target(notify
  COMMAND "${Python3_EXECUTABLE}" "${SCRIPTS_DIR}/cli.py" --test-notify
  WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}"
  USES_TERMINAL
)

add_custom_target(check
  COMMAND "${Python3_EXECUTABLE}" -m unittest discover -s tests -v
  WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}"
  USES_TERMINAL
)

enable_testing()
add_test(
  NAME unit_tests
  COMMAND "${Python3_EXECUTABLE}" -m unittest discover -s tests -v
  WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}"
)
