# Non-project Vivado build: synthesis, place, route, timing and bitstream.
# Invoked by bitstream-vivado.sh as: vivado -mode batch -source vivado.tcl -tclargs <root> <build>

set root  [lindex $argv 0]
set build [lindex $argv 1]
set part  xc7a35tcpg236-1

read_verilog -sv [lsort [glob $root/rtl/*.sv]]
read_xdc $root/constr/constraints.xdc

synth_design -top top -part $part -include_dirs $root/rtl/headers
opt_design
place_design
phys_opt_design
route_design

report_utilization    -file $build/vivado_utilisation.txt
report_timing_summary -file $build/vivado_timing.txt
write_bitstream -force $build/top.bit

if {[get_property SLACK [get_timing_paths -max_paths 1 -nworst 1 -setup]] < 0} {
    puts "ERROR: timing not met, see $build/vivado_timing.txt"
    exit 1
}
