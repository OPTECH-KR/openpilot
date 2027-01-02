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
void car_err_fun(double *nom_x, double *delta_x, double *out_7895212750645542331);
void car_inv_err_fun(double *nom_x, double *true_x, double *out_4191227074386899708);
void car_H_mod_fun(double *state, double *out_7247481932354880949);
void car_f_fun(double *state, double dt, double *out_5731264030432674014);
void car_F_fun(double *state, double dt, double *out_1396968369396332234);
void car_h_25(double *state, double *unused, double *out_7678269790599687322);
void car_H_25(double *state, double *unused, double *out_3853388563533538650);
void car_h_24(double *state, double *unused, double *out_6172757800297164511);
void car_H_24(double *state, double *unused, double *out_2124525444356224581);
void car_h_30(double *state, double *unused, double *out_3307915518860975969);
void car_H_30(double *state, double *unused, double *out_7676665168684396211);
void car_h_26(double *state, double *unused, double *out_5912320839669673620);
void car_H_26(double *state, double *unused, double *out_7157914533294339251);
void car_h_27(double *state, double *unused, double *out_8621779643501349757);
void car_H_27(double *state, double *unused, double *out_8595315593224730494);
void car_h_29(double *state, double *unused, double *out_5674053653145864796);
void car_H_29(double *state, double *unused, double *out_7166433824370004027);
void car_h_28(double *state, double *unused, double *out_3620106375840504112);
void car_H_28(double *state, double *unused, double *out_6197911232270017015);
void car_h_31(double *state, double *unused, double *out_5860187654341522961);
void car_H_31(double *state, double *unused, double *out_7516680259664195713);
void car_predict(double *in_x, double *in_P, double *in_Q, double dt);
void car_set_mass(double x);
void car_set_rotational_inertia(double x);
void car_set_center_to_front(double x);
void car_set_center_to_rear(double x);
void car_set_stiffness_front(double x);
void car_set_stiffness_rear(double x);
}