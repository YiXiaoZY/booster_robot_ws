from ament_index_python.packages import get_package_share_directory
from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument
from launch.substitutions import LaunchConfiguration
from launch_ros.actions import Node
from pathlib import Path


def generate_launch_description():
    config = Path(get_package_share_directory('wondermeet_booster_mqtt')) / 'config' / 'k1.yaml'
    return LaunchDescription([
        DeclareLaunchArgument('config', default_value=str(config)),
        Node(package='wondermeet_booster_mqtt', executable='booster_mqtt_node',
             name='wondermeet_booster_mqtt', output='screen',
             parameters=[LaunchConfiguration('config')]),
    ])
