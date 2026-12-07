FROM ros:jazzy

ENV SDL_AUDIODRIVER=dummy \
    XDG_RUNTIME_DIR=/tmp

WORKDIR /ros_ws
COPY pkgs /ros_ws/src/

RUN apt-get update && \
    apt-get install -y --no-install-recommends \
        python3-pygame \
        ros-jazzy-rmw-cyclonedds-cpp \
        ros-jazzy-cyclonedds && \
    rm -rf /var/lib/apt/lists/*

RUN /bin/bash -c "source /opt/ros/jazzy/setup.bash && \
    if [ ! -f /etc/ros/rosdep/sources.list.d/20-default.list ]; then rosdep init; fi && \
    rosdep update && \
    apt-get update && \
    rosdep install --from-paths src --ignore-src -r -y && \
    rm -rf /var/lib/apt/lists/* && \
    colcon build --packages-up-to startup_wizard && \
    rm -rf build log"

ENTRYPOINT ["/bin/bash", "-c", \
    "source /opt/ros/jazzy/setup.bash && \
     source /ros_ws/install/setup.bash && \
     ros2 run startup_wizard startup_wizard_node"]
