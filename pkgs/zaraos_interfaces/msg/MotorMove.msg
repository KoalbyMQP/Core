# Command a single motor to move to a position
string joint_name        # joint name as listed in the bridge file identified by bridge_id
float64 position         # goal position in degrees
float64 time             # seconds the move should take
uint32 bridge_id         # id returned by /motor/load_bridge; 0 = crab_api's built-in bridge
