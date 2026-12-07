from setuptools import setup

package_name = 'wondermeet_booster_control'

setup(
    name=package_name,
    version='0.2.0',
    packages=['wondermeet_control'],
    data_files=[
        ('share/ament_index/resource_index/packages', ['resource/' + package_name]),
        ('share/' + package_name, ['package.xml']),
    ],
    install_requires=['setuptools'],
    zip_safe=True,
    maintainer='WonderMeet',
    maintainer_email='dev@wondermeet.local',
    description='Robot-side signed control channel for WonderMeet.',
    license='Apache-2.0',
    entry_points={
        'console_scripts': [
            'wondermeet-control = wondermeet_control.__main__:main',
        ],
    },
)
