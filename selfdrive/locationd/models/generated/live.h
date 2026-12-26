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
void live_H(double *in_vec, double *out_3376796121465483439);
void live_err_fun(double *nom_x, double *delta_x, double *out_4037688846964570700);
void live_inv_err_fun(double *nom_x, double *true_x, double *out_5449497015763821168);
void live_H_mod_fun(double *state, double *out_5847211457944086896);
void live_f_fun(double *state, double dt, double *out_9038828346053151587);
void live_F_fun(double *state, double dt, double *out_2321284234871208441);
void live_h_4(double *state, double *unused, double *out_5694690429504659566);
void live_H_4(double *state, double *unused, double *out_7511804041729322686);
void live_h_9(double *state, double *unused, double *out_5639277743947978923);
void live_H_9(double *state, double *unused, double *out_7270614395099732041);
void live_h_10(double *state, double *unused, double *out_1234053717935069135);
void live_H_10(double *state, double *unused, double *out_1321801323242141552);
void live_h_12(double *state, double *unused, double *out_7224718324274629905);
void live_H_12(double *state, double *unused, double *out_2492347633697360891);
void live_h_31(double *state, double *unused, double *out_4881217917416879404);
void live_H_31(double *state, double *unused, double *out_253215398627652818);
void live_h_32(double *state, double *unused, double *out_4477855108930584356);
void live_H_32(double *state, double *unused, double *out_7386737585658719950);
void live_h_13(double *state, double *unused, double *out_7532318958430005491);
void live_H_13(double *state, double *unused, double *out_5678667538558354679);
void live_h_14(double *state, double *unused, double *out_5639277743947978923);
void live_H_14(double *state, double *unused, double *out_7270614395099732041);
void live_h_33(double *state, double *unused, double *out_5428940575421638937);
void live_H_33(double *state, double *unused, double *out_3403772403266510422);
void live_predict(double *in_x, double *in_P, double *in_Q, double dt);
}