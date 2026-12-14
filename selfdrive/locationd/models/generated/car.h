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
void car_err_fun(double *nom_x, double *delta_x, double *out_6141340999332826623);
void car_inv_err_fun(double *nom_x, double *true_x, double *out_2638621893012722878);
void car_H_mod_fun(double *state, double *out_4692382758331864669);
void car_f_fun(double *state, double dt, double *out_9097756453756305619);
void car_F_fun(double *state, double dt, double *out_4974704135424636556);
void car_h_25(double *state, double *unused, double *out_6779832743078121813);
void car_H_25(double *state, double *unused, double *out_3354379015862004149);
void car_h_24(double *state, double *unused, double *out_3582696878295384608);
void car_H_24(double *state, double *unused, double *out_2457006615160772816);
void car_h_30(double *state, double *unused, double *out_3773971835746906444);
void car_H_30(double *state, double *unused, double *out_3562311325629612606);
void car_h_26(double *state, double *unused, double *out_5690803065955804407);
void car_H_26(double *state, double *unused, double *out_7095882334736060373);
void car_h_27(double *state, double *unused, double *out_1778159475417276168);
void car_H_27(double *state, double *unused, double *out_1387548013829187695);
void car_h_29(double *state, double *unused, double *out_5876462773696648032);
void car_H_29(double *state, double *unused, double *out_325814713040363338);
void car_h_28(double *state, double *unused, double *out_4590711578687129551);
void car_H_28(double *state, double *unused, double *out_5408213730109893912);
void car_h_31(double *state, double *unused, double *out_7055026805362627702);
void car_H_31(double *state, double *unused, double *out_3323733053985043721);
void car_predict(double *in_x, double *in_P, double *in_Q, double dt);
void car_set_mass(double x);
void car_set_rotational_inertia(double x);
void car_set_center_to_front(double x);
void car_set_center_to_rear(double x);
void car_set_stiffness_front(double x);
void car_set_stiffness_rear(double x);
}