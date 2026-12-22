# E5: static timing analysis of the synthesised netlist with OpenSTA (runs in the
# gls-opensta container, see sta/build_sta.sh and sta/run_sta.sh).
#
# Environment: LIB (liberty), NETLIST, PERIOD (ns), OUT (directory), TAG (file prefix)
#
# Constraints follow the cocotb testbench, which drives every input on the FALLING edge of
# pclk and samples every output on the falling edge (tb/env.py):
#   * inputs arrive half a period after the rising edge   -> set_input_delay  P/2
#   * outputs must be valid half a period after it        -> set_output_delay P/2
#   * flop to flop gets the whole period
# presetn is an input like the others, so its recovery / removal checks against pclk use the
# same half-period budget (the testbench releases reset on a falling edge as well); it has
# its own path group, `reset`.
# Path groups keep the four kinds of path apart so each one's minimum period can be derived
# from its slack (sta/sta_report.py):
#   reg2reg: Tmin = P - slack        in2reg, reg2out, reset: Tmin = P - 2*slack (half period)
#   in2out : inputs and outputs both on the falling edge; must not exist (checked)

set lib     $::env(LIB)
set netlist $::env(NETLIST)
set period  $::env(PERIOD)
set out     $::env(OUT)
set tag     $::env(TAG)
set half    [expr {$period / 2.0}]

read_liberty $lib
read_verilog $netlist
link_design apb_fifo

create_clock -name pclk -period $period [get_ports pclk]
set inputs [delete_from_list [all_inputs] [get_ports pclk]]
set_input_delay  $half -clock pclk $inputs
set_output_delay $half -clock pclk [all_outputs]
set_input_transition 0.1 $inputs
set_load 0.02 [all_outputs]
# ideal clock network (no CTS in this flow); the clock pin transition is still applied
set_input_transition 0.1 [get_ports pclk]

# presetn gets its own group: its checks are recovery (max) and removal (min) at the DFFSR R pins
set data_in [delete_from_list $inputs [get_ports presetn]]
group_path -name reset   -from [get_ports presetn]
group_path -name in2out  -from $data_in -to [all_outputs]
group_path -name in2reg  -from $data_in
group_path -name reg2out -to   [all_outputs]

# OpenSTA report commands accept `>> file` to append to a file
set rpt "$out/${tag}_timing.rpt"
set f [open $rpt w]
puts $f "liberty $lib\nnetlist $netlist\nperiod $period ns (inputs and outputs at P/2)\n"
close $f
report_checks -path_delay max -group_path_count 1 -fields {slew cap input_pins} -digits 3 >> $rpt
report_checks -path_delay min -group_path_count 1 -digits 3 >> $rpt
report_check_types -max_slew -max_capacitance -max_fanout -violators >> $rpt
report_tns >> $rpt
report_wns >> $rpt
report_clock_min_period >> $rpt

# machine-readable worst slacks per group, setup (max) and hold (min)
set j [open "$out/${tag}_slack.txt" w]
foreach grp {pclk in2reg reg2out in2out reset} {
    foreach d {max min} {
        set paths [find_timing_paths -path_delay $d -path_group $grp -group_path_count 1]
        if {[llength $paths] == 0} {
            puts $j "$grp $d none"
        } else {
            set p [lindex $paths 0]
            puts $j "$grp $d [get_property $p slack] [get_full_name [get_property $p startpoint]] [get_full_name [get_property $p endpoint]]"
        }
    }
}
close $j

write_sdf -divider . -digits 4 -no_timestamp "$out/${tag}.sdf"
puts "wrote $out/${tag}_timing.rpt $out/${tag}_slack.txt $out/${tag}.sdf"
