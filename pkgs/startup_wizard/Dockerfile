FROM ros:humble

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
        ros-humble-cyclonedds \
        ca-certificates \
        curl && \
    rm -rf /var/lib/apt/lists/*

ARG NERDCTL_VERSION=1.7.3
ARG TARGETARCH
RUN curl -fsSL "https://github.com/containerd/nerdctl/releases/download/v${NERDCTL_VERSION}/nerdctl-${NERDCTL_VERSION}-linux-${TARGETARCH:-arm64}.tar.gz" \
        | tar -xz -C /usr/local/bin nerdctl && \
    nerdctl --version

RUN /bin/bash -c "source /opt/ros/humble/setup.bash && \
    if [ ! -f /etc/ros/rosdep/sources.list.d/20-default.list ]; then rosdep init; fi && \
    rosdep update && \
    rosdep install --from-paths src/startup_wizard src/zaraos_interfaces --ignore-src -r -y && \
    colcon build --packages-up-to startup_wizard && \
    rm -rf build log"

ENTRYPOINT ["/bin/bash", "-c", \
    "source /opt/ros/humble/setup.bash && \
     source /ros_ws/install/setup.bash && \
     ros2 run startup_wizard startup_wizard_node"]
