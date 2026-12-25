#pragma once
#include "rednose/helpers/common_ekf.h"
extern "C" {
void car_update_25(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea);
void car_update_24(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea);
void car_update_30(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea);
void car_update_26(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea);
void car_update_27(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea);
void car_update_29(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea);
void car_update_28(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea);
void car_update_31(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea);
void car_err_fun(double *nom_x, double *delta_x, double *out_5263322244031905622);
void car_inv_err_fun(double *nom_x, double *true_x, double *out_2147716745323020904);
void car_H_mod_fun(double *state, double *out_528262505818174064);
void car_f_fun(double *state, double dt, double *out_7594634638073240626);
void car_F_fun(double *state, double dt, double *out_314101238823289592);
void car_h_25(double *state, double *unused, double *out_1987872568343763052);
void car_H_25(double *state, double *unused, double *out_7376220143933813469);
void car_h_24(double *state, double *unused, double *out_8837800869427468465);
void car_H_24(double *state, double *unused, double *out_5203570544928313903);
void car_h_30(double *state, double *unused, double *out_5775392688476909389);
void car_H_30(double *state, double *unused, double *out_8552190971268489520);
void car_h_26(double *state, double *unused, double *out_7669678117571796582);
void car_H_26(double *state, double *unused, double *out_7765997960014937546);
void car_h_27(double *state, double *unused, double *out_1048913483100569633);
void car_H_27(double *state, double *unused, double *out_6328596900084546303);
void car_h_29(double *state, double *unused, double *out_773719420816063744);
void car_H_29(double *state, double *unused, double *out_8041959626954097336);
void car_h_28(double *state, double *unused, double *out_1992423336002232068);
void car_H_28(double *state, double *unused, double *out_5322385429685923706);
void car_h_31(double *state, double *unused, double *out_5893400082410286133);
void car_H_31(double *state, double *unused, double *out_3993848679263920894);
void car_predict(double *in_x, double *in_P, double *in_Q, double dt);
void car_set_mass(double x);
void car_set_rotational_inertia(double x);
void car_set_center_to_front(double x);
void car_set_center_to_rear(double x);
void car_set_stiffness_front(double x);
void car_set_stiffness_rear(double x);
}