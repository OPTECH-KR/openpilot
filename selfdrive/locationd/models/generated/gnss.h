#pragma once
#include "rednose/helpers/common_ekf.h"
extern "C" {
void gnss_update_6(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea);
void gnss_update_20(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea);
void gnss_update_7(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea);
void gnss_update_21(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea);
void gnss_err_fun(double *nom_x, double *delta_x, double *out_3145840080673413003);
void gnss_inv_err_fun(double *nom_x, double *true_x, double *out_3428438875733987221);
void gnss_H_mod_fun(double *state, double *out_2257579711694838432);
void gnss_f_fun(double *state, double dt, double *out_8601483131732566835);
void gnss_F_fun(double *state, double dt, double *out_5971812486365823106);
void gnss_h_6(double *state, double *sat_pos, double *out_7693034676994808719);
void gnss_H_6(double *state, double *sat_pos, double *out_99200281147930517);
void gnss_h_20(double *state, double *sat_pos, double *out_5657847206602302977);
void gnss_H_20(double *state, double *sat_pos, double *out_8788221274142427341);
void gnss_h_7(double *state, double *sat_pos_vel, double *out_6155538606744170964);
void gnss_H_7(double *state, double *sat_pos_vel, double *out_6608812959084349079);
void gnss_h_21(double *state, double *sat_pos_vel, double *out_6155538606744170964);
void gnss_H_21(double *state, double *sat_pos_vel, double *out_6608812959084349079);
void gnss_predict(double *in_x, double *in_P, double *in_Q, double dt);
}