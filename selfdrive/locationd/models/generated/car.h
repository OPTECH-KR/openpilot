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
void car_err_fun(double *nom_x, double *delta_x, double *out_3875977719314526421);
void car_inv_err_fun(double *nom_x, double *true_x, double *out_5977516712288671226);
void car_H_mod_fun(double *state, double *out_1261502648219500625);
void car_f_fun(double *state, double dt, double *out_4807055988053502738);
void car_F_fun(double *state, double dt, double *out_7787835984950599018);
void car_h_25(double *state, double *unused, double *out_5049501504512831098);
void car_H_25(double *state, double *unused, double *out_4509247373287783430);
void car_h_24(double *state, double *unused, double *out_6519640852204247380);
void car_H_24(double *state, double *unused, double *out_7283291242313582429);
void car_h_30(double *state, double *unused, double *out_5875153610300673954);
void car_H_30(double *state, double *unused, double *out_18448956839824768);
void car_h_26(double *state, double *unused, double *out_3775280999142880522);
void car_H_26(double *state, double *unused, double *out_767744054413727206);
void car_h_27(double *state, double *unused, double *out_47828236851985453);
void car_H_27(double *state, double *unused, double *out_2205145114344118449);
void car_h_29(double *state, double *unused, double *out_3589621291402036897);
void car_H_29(double *state, double *unused, double *out_491782387474567416);
void car_h_28(double *state, double *unused, double *out_3084614288296318138);
void car_H_28(double *state, double *unused, double *out_4590616629594963158);
void car_h_31(double *state, double *unused, double *out_2713763752307841343);
void car_H_31(double *state, double *unused, double *out_141535952180375730);
void car_predict(double *in_x, double *in_P, double *in_Q, double dt);
void car_set_mass(double x);
void car_set_rotational_inertia(double x);
void car_set_center_to_front(double x);
void car_set_center_to_rear(double x);
void car_set_stiffness_front(double x);
void car_set_stiffness_rear(double x);
}