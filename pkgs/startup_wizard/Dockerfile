FROM ros:jazzy

# LIBGL_ALWAYS_SOFTWARE: Ubuntu 22.04's Mesa (23.2) predates Pi 5 GPU (V3D 7.1)
# support, so draw with Mesa's software renderer (kms_swrast) and let vc4
# only scan the frames out to HDMI. Plenty fast for the setup screens.
ENV SDL_AUDIODRIVER=dummy \
    XDG_RUNTIME_DIR=/tmp \
    LIBGL_ALWAYS_SOFTWARE=1

WORKDIR /ros_ws
COPY pkgs /ros_ws/src/

RUN apt-get update && \
    apt-get install -y --no-install-recommends \
        python3-pygame \
        libgl1-mesa-dri \
        libegl1 \
        libegl-mesa0 \
        libgles2 \
        libgl1 \
        libopengl0 \
        python3-dbus \
        python3-gi \
        ros-humble-rmw-cyclonedds-cpp \
        ros-humble-cyclonedds && \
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
