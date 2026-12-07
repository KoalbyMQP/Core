FROM ros:jazzy

WORKDIR /ros_ws
COPY pkgs /ros_ws/src/

RUN /bin/bash -c "source /opt/ros/jazzy/setup.bash && \
    if [ ! -f /etc/ros/rosdep/sources.list.d/20-default.list ]; then rosdep init; fi && \
    rosdep update && \
    apt-get update && \
    rosdep install --from-paths src --ignore-src -r -y && \
    rm -rf /var/lib/apt/lists/* && \
    colcon build --packages-up-to zaraos_interfaces && \
    rm -rf build log"

CMD ["/bin/bash", "-c", "source /opt/ros/jazzy/setup.bash && source /ros_ws/install/setup.bash && exec bash"]
