#pragma once
#include "rednose/helpers/common_ekf.h"
extern "C" {
void live_update_4(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea);
void live_update_9(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea);
void live_update_10(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea);
void live_update_12(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea);
void live_update_35(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea);
void live_update_32(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea);
void live_update_13(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea);
void live_update_14(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea);
void live_update_33(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea);
void live_H(double *in_vec, double *out_8340524780536516396);
void live_err_fun(double *nom_x, double *delta_x, double *out_37385597511181727);
void live_inv_err_fun(double *nom_x, double *true_x, double *out_3618036398184189814);
void live_H_mod_fun(double *state, double *out_4797691638973001849);
void live_f_fun(double *state, double dt, double *out_8447737808124350629);
void live_F_fun(double *state, double dt, double *out_7864895918393307904);
void live_h_4(double *state, double *unused, double *out_5828528362581737159);
void live_H_4(double *state, double *unused, double *out_7832525873108037646);
void live_h_9(double *state, double *unused, double *out_662993166789012159);
void live_H_9(double *state, double *unused, double *out_8073715519737628291);
void live_h_10(double *state, double *unused, double *out_7895307882288334473);
void live_H_10(double *state, double *unused, double *out_6033714748045261825);
void live_h_12(double *state, double *unused, double *out_1235890488448511479);
void live_H_12(double *state, double *unused, double *out_5594761792569552175);
void live_h_35(double *state, double *unused, double *out_4563255988824059454);
void live_H_35(double *state, double *unused, double *out_7247556143228906594);
void live_h_32(double *state, double *unused, double *out_8068715547267736348);
void live_H_32(double *state, double *unused, double *out_7116391358288166125);
void live_h_13(double *state, double *unused, double *out_6779972452743419872);
void live_H_13(double *state, double *unused, double *out_6469204697717850935);
void live_h_14(double *state, double *unused, double *out_662993166789012159);
void live_H_14(double *state, double *unused, double *out_8073715519737628291);
void live_h_33(double *state, double *unused, double *out_714264261177770006);
void live_H_33(double *state, double *unused, double *out_4096999138590048990);
void live_predict(double *in_x, double *in_P, double *in_Q, double dt);
}