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
void live_H(double *in_vec, double *out_1020443251418494491);
void live_err_fun(double *nom_x, double *delta_x, double *out_1806112315992263942);
void live_inv_err_fun(double *nom_x, double *true_x, double *out_8772439325566528053);
void live_H_mod_fun(double *state, double *out_6928255986447826360);
void live_f_fun(double *state, double dt, double *out_6751345827926007894);
void live_F_fun(double *state, double dt, double *out_449110589542937134);
void live_h_4(double *state, double *unused, double *out_8707145996969762291);
void live_H_4(double *state, double *unused, double *out_5928141004612522828);
void live_h_9(double *state, double *unused, double *out_1186455702362293744);
void live_H_9(double *state, double *unused, double *out_5686951357982932183);
void live_h_10(double *state, double *unused, double *out_1191400263217209940);
void live_H_10(double *state, double *unused, double *out_3191046664468175425);
void live_h_12(double *state, double *unused, double *out_938909370269359620);
void live_H_12(double *state, double *unused, double *out_908684596580561033);
void live_h_31(double *state, double *unused, double *out_4231253650236775844);
void live_H_31(double *state, double *unused, double *out_2561478947239915452);
void live_h_32(double *state, double *unused, double *out_2872785493404659665);
void live_H_32(double *state, double *unused, double *out_6780178184911824522);
void live_h_13(double *state, double *unused, double *out_5613808120034715661);
void live_H_13(double *state, double *unused, double *out_2808710814852046612);
void live_h_14(double *state, double *unused, double *out_1186455702362293744);
void live_H_14(double *state, double *unused, double *out_5686951357982932183);
void live_h_33(double *state, double *unused, double *out_35452376800806227);
void live_H_33(double *state, double *unused, double *out_589078057398942152);
void live_predict(double *in_x, double *in_P, double *in_Q, double dt);
}