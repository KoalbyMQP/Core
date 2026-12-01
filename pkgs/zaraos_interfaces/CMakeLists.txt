cmake_minimum_required(VERSION 3.8)
project(zaraos_interfaces)

if(CMAKE_COMPILER_IS_GNUCXX OR CMAKE_CXX_COMPILER_ID MATCHES "Clang")
  add_compile_options(-Wall -Wextra -Wpedantic)
endif()

# Find dependencies
find_package(ament_cmake REQUIRED)
find_package(ament_cmake_python REQUIRED)
find_package(rosidl_default_generators REQUIRED)
find_package(std_msgs REQUIRED)
find_package(builtin_interfaces REQUIRED)

# Generate interfaces
rosidl_generate_interfaces(${PROJECT_NAME}
  "msg/AuthCode.msg"
  "msg/AuthStatus.msg"
  "msg/InstanceState.msg"
  "msg/LogLine.msg"
  "msg/MotorMove.msg"
  "msg/SystemError.msg"
  "srv/Command.srv"
  "srv/GetMotorState.srv"
  "srv/LoadBridge.srv"
  "srv/WifiScan.srv"
  "srv/WifiConnect.srv"
  DEPENDENCIES std_msgs builtin_interfaces
)

# zara_commands package
ament_python_install_package(zara_commands)

if(BUILD_TESTING)
  find_package(ament_lint_auto REQUIRED)
  ament_lint_auto_find_test_dependencies()
endif()

ament_package()
