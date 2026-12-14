#pragma once
#include "rednose/helpers/common_ekf.h"
extern "C" {
void live_update_4(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea);
void live_update_9(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea);
void live_update_10(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea);
void live_update_12(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea);
void live_update_31(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea);
void live_update_32(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea);
void live_update_13(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea);
void live_update_14(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea);
void live_update_33(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea);
void live_H(double *in_vec, double *out_1813096928880840572);
void live_err_fun(double *nom_x, double *delta_x, double *out_7493429271218534933);
void live_inv_err_fun(double *nom_x, double *true_x, double *out_3382688647862819285);
void live_H_mod_fun(double *state, double *out_8354928358850143775);
void live_f_fun(double *state, double dt, double *out_2090375897028745628);
void live_F_fun(double *state, double dt, double *out_3730860104099515118);
void live_h_4(double *state, double *unused, double *out_5858418872178427531);
void live_H_4(double *state, double *unused, double *out_194389020789748437);
void live_h_9(double *state, double *unused, double *out_1154520572826243442);
void live_H_9(double *state, double *unused, double *out_7481607956054195907);
void live_h_10(double *state, double *unused, double *out_5446114290788002865);
void live_H_10(double *state, double *unused, double *out_8407842502982034367);
void live_h_12(double *state, double *unused, double *out_3555435385001532028);
void live_H_12(double *state, double *unused, double *out_7861517334472198929);
void live_h_31(double *state, double *unused, double *out_8606582167868026327);
void live_H_31(double *state, double *unused, double *out_7839663706912338978);
void live_h_32(double *state, double *unused, double *out_8177968439446100156);
void live_H_32(double *state, double *unused, double *out_2038359334704726420);
void live_h_13(double *state, double *unused, double *out_769043900331657107);
void live_H_13(double *state, double *unused, double *out_264705084800980084);
void live_h_14(double *state, double *unused, double *out_1154520572826243442);
void live_H_14(double *state, double *unused, double *out_7481607956054195907);
void live_h_33(double *state, double *unused, double *out_8164285458935441388);
void live_H_33(double *state, double *unused, double *out_4689106702273481374);
void live_predict(double *in_x, double *in_P, double *in_Q, double dt);
}