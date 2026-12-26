#include "gnss.h"

namespace {
#define DIM 11
#define EDIM 11
#define MEDIM 11
typedef void (*Hfun)(double *, double *, double *);
const static double MAHA_THRESH_6 = 3.8414588206941227;
const static double MAHA_THRESH_20 = 3.8414588206941227;
const static double MAHA_THRESH_7 = 3.8414588206941227;
const static double MAHA_THRESH_21 = 3.8414588206941227;

/******************************************************************************
 *                       Code generated with sympy 1.9                        *
 *                                                                            *
 *              See http://www.sympy.org/ for more information.               *
 *                                                                            *
 *                         This file is part of 'ekf'                         *
 ******************************************************************************/
void err_fun(double *nom_x, double *delta_x, double *out_3145840080673413003) {
   out_3145840080673413003[0] = delta_x[0] + nom_x[0];
   out_3145840080673413003[1] = delta_x[1] + nom_x[1];
   out_3145840080673413003[2] = delta_x[2] + nom_x[2];
   out_3145840080673413003[3] = delta_x[3] + nom_x[3];
   out_3145840080673413003[4] = delta_x[4] + nom_x[4];
   out_3145840080673413003[5] = delta_x[5] + nom_x[5];
   out_3145840080673413003[6] = delta_x[6] + nom_x[6];
   out_3145840080673413003[7] = delta_x[7] + nom_x[7];
   out_3145840080673413003[8] = delta_x[8] + nom_x[8];
   out_3145840080673413003[9] = delta_x[9] + nom_x[9];
   out_3145840080673413003[10] = delta_x[10] + nom_x[10];
}
void inv_err_fun(double *nom_x, double *true_x, double *out_3428438875733987221) {
   out_3428438875733987221[0] = -nom_x[0] + true_x[0];
   out_3428438875733987221[1] = -nom_x[1] + true_x[1];
   out_3428438875733987221[2] = -nom_x[2] + true_x[2];
   out_3428438875733987221[3] = -nom_x[3] + true_x[3];
   out_3428438875733987221[4] = -nom_x[4] + true_x[4];
   out_3428438875733987221[5] = -nom_x[5] + true_x[5];
   out_3428438875733987221[6] = -nom_x[6] + true_x[6];
   out_3428438875733987221[7] = -nom_x[7] + true_x[7];
   out_3428438875733987221[8] = -nom_x[8] + true_x[8];
   out_3428438875733987221[9] = -nom_x[9] + true_x[9];
   out_3428438875733987221[10] = -nom_x[10] + true_x[10];
}
void H_mod_fun(double *state, double *out_2257579711694838432) {
   out_2257579711694838432[0] = 1.0;
   out_2257579711694838432[1] = 0;
   out_2257579711694838432[2] = 0;
   out_2257579711694838432[3] = 0;
   out_2257579711694838432[4] = 0;
   out_2257579711694838432[5] = 0;
   out_2257579711694838432[6] = 0;
   out_2257579711694838432[7] = 0;
   out_2257579711694838432[8] = 0;
   out_2257579711694838432[9] = 0;
   out_2257579711694838432[10] = 0;
   out_2257579711694838432[11] = 0;
   out_2257579711694838432[12] = 1.0;
   out_2257579711694838432[13] = 0;
   out_2257579711694838432[14] = 0;
   out_2257579711694838432[15] = 0;
   out_2257579711694838432[16] = 0;
   out_2257579711694838432[17] = 0;
   out_2257579711694838432[18] = 0;
   out_2257579711694838432[19] = 0;
   out_2257579711694838432[20] = 0;
   out_2257579711694838432[21] = 0;
   out_2257579711694838432[22] = 0;
   out_2257579711694838432[23] = 0;
   out_2257579711694838432[24] = 1.0;
   out_2257579711694838432[25] = 0;
   out_2257579711694838432[26] = 0;
   out_2257579711694838432[27] = 0;
   out_2257579711694838432[28] = 0;
   out_2257579711694838432[29] = 0;
   out_2257579711694838432[30] = 0;
   out_2257579711694838432[31] = 0;
   out_2257579711694838432[32] = 0;
   out_2257579711694838432[33] = 0;
   out_2257579711694838432[34] = 0;
   out_2257579711694838432[35] = 0;
   out_2257579711694838432[36] = 1.0;
   out_2257579711694838432[37] = 0;
   out_2257579711694838432[38] = 0;
   out_2257579711694838432[39] = 0;
   out_2257579711694838432[40] = 0;
   out_2257579711694838432[41] = 0;
   out_2257579711694838432[42] = 0;
   out_2257579711694838432[43] = 0;
   out_2257579711694838432[44] = 0;
   out_2257579711694838432[45] = 0;
   out_2257579711694838432[46] = 0;
   out_2257579711694838432[47] = 0;
   out_2257579711694838432[48] = 1.0;
   out_2257579711694838432[49] = 0;
   out_2257579711694838432[50] = 0;
   out_2257579711694838432[51] = 0;
   out_2257579711694838432[52] = 0;
   out_2257579711694838432[53] = 0;
   out_2257579711694838432[54] = 0;
   out_2257579711694838432[55] = 0;
   out_2257579711694838432[56] = 0;
   out_2257579711694838432[57] = 0;
   out_2257579711694838432[58] = 0;
   out_2257579711694838432[59] = 0;
   out_2257579711694838432[60] = 1.0;
   out_2257579711694838432[61] = 0;
   out_2257579711694838432[62] = 0;
   out_2257579711694838432[63] = 0;
   out_2257579711694838432[64] = 0;
   out_2257579711694838432[65] = 0;
   out_2257579711694838432[66] = 0;
   out_2257579711694838432[67] = 0;
   out_2257579711694838432[68] = 0;
   out_2257579711694838432[69] = 0;
   out_2257579711694838432[70] = 0;
   out_2257579711694838432[71] = 0;
   out_2257579711694838432[72] = 1.0;
   out_2257579711694838432[73] = 0;
   out_2257579711694838432[74] = 0;
   out_2257579711694838432[75] = 0;
   out_2257579711694838432[76] = 0;
   out_2257579711694838432[77] = 0;
   out_2257579711694838432[78] = 0;
   out_2257579711694838432[79] = 0;
   out_2257579711694838432[80] = 0;
   out_2257579711694838432[81] = 0;
   out_2257579711694838432[82] = 0;
   out_2257579711694838432[83] = 0;
   out_2257579711694838432[84] = 1.0;
   out_2257579711694838432[85] = 0;
   out_2257579711694838432[86] = 0;
   out_2257579711694838432[87] = 0;
   out_2257579711694838432[88] = 0;
   out_2257579711694838432[89] = 0;
   out_2257579711694838432[90] = 0;
   out_2257579711694838432[91] = 0;
   out_2257579711694838432[92] = 0;
   out_2257579711694838432[93] = 0;
   out_2257579711694838432[94] = 0;
   out_2257579711694838432[95] = 0;
   out_2257579711694838432[96] = 1.0;
   out_2257579711694838432[97] = 0;
   out_2257579711694838432[98] = 0;
   out_2257579711694838432[99] = 0;
   out_2257579711694838432[100] = 0;
   out_2257579711694838432[101] = 0;
   out_2257579711694838432[102] = 0;
   out_2257579711694838432[103] = 0;
   out_2257579711694838432[104] = 0;
   out_2257579711694838432[105] = 0;
   out_2257579711694838432[106] = 0;
   out_2257579711694838432[107] = 0;
   out_2257579711694838432[108] = 1.0;
   out_2257579711694838432[109] = 0;
   out_2257579711694838432[110] = 0;
   out_2257579711694838432[111] = 0;
   out_2257579711694838432[112] = 0;
   out_2257579711694838432[113] = 0;
   out_2257579711694838432[114] = 0;
   out_2257579711694838432[115] = 0;
   out_2257579711694838432[116] = 0;
   out_2257579711694838432[117] = 0;
   out_2257579711694838432[118] = 0;
   out_2257579711694838432[119] = 0;
   out_2257579711694838432[120] = 1.0;
}
void f_fun(double *state, double dt, double *out_8601483131732566835) {
   out_8601483131732566835[0] = dt*state[3] + state[0];
   out_8601483131732566835[1] = dt*state[4] + state[1];
   out_8601483131732566835[2] = dt*state[5] + state[2];
   out_8601483131732566835[3] = state[3];
   out_8601483131732566835[4] = state[4];
   out_8601483131732566835[5] = state[5];
   out_8601483131732566835[6] = dt*state[7] + state[6];
   out_8601483131732566835[7] = dt*state[8] + state[7];
   out_8601483131732566835[8] = state[8];
   out_8601483131732566835[9] = state[9];
   out_8601483131732566835[10] = state[10];
}
void F_fun(double *state, double dt, double *out_5971812486365823106) {
   out_5971812486365823106[0] = 1;
   out_5971812486365823106[1] = 0;
   out_5971812486365823106[2] = 0;
   out_5971812486365823106[3] = dt;
   out_5971812486365823106[4] = 0;
   out_5971812486365823106[5] = 0;
   out_5971812486365823106[6] = 0;
   out_5971812486365823106[7] = 0;
   out_5971812486365823106[8] = 0;
   out_5971812486365823106[9] = 0;
   out_5971812486365823106[10] = 0;
   out_5971812486365823106[11] = 0;
   out_5971812486365823106[12] = 1;
   out_5971812486365823106[13] = 0;
   out_5971812486365823106[14] = 0;
   out_5971812486365823106[15] = dt;
   out_5971812486365823106[16] = 0;
   out_5971812486365823106[17] = 0;
   out_5971812486365823106[18] = 0;
   out_5971812486365823106[19] = 0;
   out_5971812486365823106[20] = 0;
   out_5971812486365823106[21] = 0;
   out_5971812486365823106[22] = 0;
   out_5971812486365823106[23] = 0;
   out_5971812486365823106[24] = 1;
   out_5971812486365823106[25] = 0;
   out_5971812486365823106[26] = 0;
   out_5971812486365823106[27] = dt;
   out_5971812486365823106[28] = 0;
   out_5971812486365823106[29] = 0;
   out_5971812486365823106[30] = 0;
   out_5971812486365823106[31] = 0;
   out_5971812486365823106[32] = 0;
   out_5971812486365823106[33] = 0;
   out_5971812486365823106[34] = 0;
   out_5971812486365823106[35] = 0;
   out_5971812486365823106[36] = 1;
   out_5971812486365823106[37] = 0;
   out_5971812486365823106[38] = 0;
   out_5971812486365823106[39] = 0;
   out_5971812486365823106[40] = 0;
   out_5971812486365823106[41] = 0;
   out_5971812486365823106[42] = 0;
   out_5971812486365823106[43] = 0;
   out_5971812486365823106[44] = 0;
   out_5971812486365823106[45] = 0;
   out_5971812486365823106[46] = 0;
   out_5971812486365823106[47] = 0;
   out_5971812486365823106[48] = 1;
   out_5971812486365823106[49] = 0;
   out_5971812486365823106[50] = 0;
   out_5971812486365823106[51] = 0;
   out_5971812486365823106[52] = 0;
   out_5971812486365823106[53] = 0;
   out_5971812486365823106[54] = 0;
   out_5971812486365823106[55] = 0;
   out_5971812486365823106[56] = 0;
   out_5971812486365823106[57] = 0;
   out_5971812486365823106[58] = 0;
   out_5971812486365823106[59] = 0;
   out_5971812486365823106[60] = 1;
   out_5971812486365823106[61] = 0;
   out_5971812486365823106[62] = 0;
   out_5971812486365823106[63] = 0;
   out_5971812486365823106[64] = 0;
   out_5971812486365823106[65] = 0;
   out_5971812486365823106[66] = 0;
   out_5971812486365823106[67] = 0;
   out_5971812486365823106[68] = 0;
   out_5971812486365823106[69] = 0;
   out_5971812486365823106[70] = 0;
   out_5971812486365823106[71] = 0;
   out_5971812486365823106[72] = 1;
   out_5971812486365823106[73] = dt;
   out_5971812486365823106[74] = 0;
   out_5971812486365823106[75] = 0;
   out_5971812486365823106[76] = 0;
   out_5971812486365823106[77] = 0;
   out_5971812486365823106[78] = 0;
   out_5971812486365823106[79] = 0;
   out_5971812486365823106[80] = 0;
   out_5971812486365823106[81] = 0;
   out_5971812486365823106[82] = 0;
   out_5971812486365823106[83] = 0;
   out_5971812486365823106[84] = 1;
   out_5971812486365823106[85] = dt;
   out_5971812486365823106[86] = 0;
   out_5971812486365823106[87] = 0;
   out_5971812486365823106[88] = 0;
   out_5971812486365823106[89] = 0;
   out_5971812486365823106[90] = 0;
   out_5971812486365823106[91] = 0;
   out_5971812486365823106[92] = 0;
   out_5971812486365823106[93] = 0;
   out_5971812486365823106[94] = 0;
   out_5971812486365823106[95] = 0;
   out_5971812486365823106[96] = 1;
   out_5971812486365823106[97] = 0;
   out_5971812486365823106[98] = 0;
   out_5971812486365823106[99] = 0;
   out_5971812486365823106[100] = 0;
   out_5971812486365823106[101] = 0;
   out_5971812486365823106[102] = 0;
   out_5971812486365823106[103] = 0;
   out_5971812486365823106[104] = 0;
   out_5971812486365823106[105] = 0;
   out_5971812486365823106[106] = 0;
   out_5971812486365823106[107] = 0;
   out_5971812486365823106[108] = 1;
   out_5971812486365823106[109] = 0;
   out_5971812486365823106[110] = 0;
   out_5971812486365823106[111] = 0;
   out_5971812486365823106[112] = 0;
   out_5971812486365823106[113] = 0;
   out_5971812486365823106[114] = 0;
   out_5971812486365823106[115] = 0;
   out_5971812486365823106[116] = 0;
   out_5971812486365823106[117] = 0;
   out_5971812486365823106[118] = 0;
   out_5971812486365823106[119] = 0;
   out_5971812486365823106[120] = 1;
}
void h_6(double *state, double *sat_pos, double *out_7693034676994808719) {
   out_7693034676994808719[0] = sqrt(pow(-sat_pos[0] + state[0], 2) + pow(-sat_pos[1] + state[1], 2) + pow(-sat_pos[2] + state[2], 2)) + state[6];
}
void H_6(double *state, double *sat_pos, double *out_99200281147930517) {
   out_99200281147930517[0] = (-sat_pos[0] + state[0])/sqrt(pow(-sat_pos[0] + state[0], 2) + pow(-sat_pos[1] + state[1], 2) + pow(-sat_pos[2] + state[2], 2));
   out_99200281147930517[1] = (-sat_pos[1] + state[1])/sqrt(pow(-sat_pos[0] + state[0], 2) + pow(-sat_pos[1] + state[1], 2) + pow(-sat_pos[2] + state[2], 2));
   out_99200281147930517[2] = (-sat_pos[2] + state[2])/sqrt(pow(-sat_pos[0] + state[0], 2) + pow(-sat_pos[1] + state[1], 2) + pow(-sat_pos[2] + state[2], 2));
   out_99200281147930517[3] = 0;
   out_99200281147930517[4] = 0;
   out_99200281147930517[5] = 0;
   out_99200281147930517[6] = 1;
   out_99200281147930517[7] = 0;
   out_99200281147930517[8] = 0;
   out_99200281147930517[9] = 0;
   out_99200281147930517[10] = 0;
}
void h_20(double *state, double *sat_pos, double *out_5657847206602302977) {
   out_5657847206602302977[0] = sqrt(pow(-sat_pos[0] + state[0], 2) + pow(-sat_pos[1] + state[1], 2) + pow(-sat_pos[2] + state[2], 2)) + sat_pos[3]*state[10] + state[6] + state[9];
}
void H_20(double *state, double *sat_pos, double *out_8788221274142427341) {
   out_8788221274142427341[0] = (-sat_pos[0] + state[0])/sqrt(pow(-sat_pos[0] + state[0], 2) + pow(-sat_pos[1] + state[1], 2) + pow(-sat_pos[2] + state[2], 2));
   out_8788221274142427341[1] = (-sat_pos[1] + state[1])/sqrt(pow(-sat_pos[0] + state[0], 2) + pow(-sat_pos[1] + state[1], 2) + pow(-sat_pos[2] + state[2], 2));
   out_8788221274142427341[2] = (-sat_pos[2] + state[2])/sqrt(pow(-sat_pos[0] + state[0], 2) + pow(-sat_pos[1] + state[1], 2) + pow(-sat_pos[2] + state[2], 2));
   out_8788221274142427341[3] = 0;
   out_8788221274142427341[4] = 0;
   out_8788221274142427341[5] = 0;
   out_8788221274142427341[6] = 1;
   out_8788221274142427341[7] = 0;
   out_8788221274142427341[8] = 0;
   out_8788221274142427341[9] = 1;
   out_8788221274142427341[10] = sat_pos[3];
}
void h_7(double *state, double *sat_pos_vel, double *out_6155538606744170964) {
   out_6155538606744170964[0] = (sat_pos_vel[0] - state[0])*(sat_pos_vel[3] - state[3])/sqrt(pow(sat_pos_vel[0] - state[0], 2) + pow(sat_pos_vel[1] - state[1], 2) + pow(sat_pos_vel[2] - state[2], 2)) + (sat_pos_vel[1] - state[1])*(sat_pos_vel[4] - state[4])/sqrt(pow(sat_pos_vel[0] - state[0], 2) + pow(sat_pos_vel[1] - state[1], 2) + pow(sat_pos_vel[2] - state[2], 2)) + (sat_pos_vel[2] - state[2])*(sat_pos_vel[5] - state[5])/sqrt(pow(sat_pos_vel[0] - state[0], 2) + pow(sat_pos_vel[1] - state[1], 2) + pow(sat_pos_vel[2] - state[2], 2)) + state[7];
}
void H_7(double *state, double *sat_pos_vel, double *out_6608812959084349079) {
   out_6608812959084349079[0] = pow(sat_pos_vel[0] - state[0], 2)*(sat_pos_vel[3] - state[3])/pow(pow(sat_pos_vel[0] - state[0], 2) + pow(sat_pos_vel[1] - state[1], 2) + pow(sat_pos_vel[2] - state[2], 2), 3.0/2.0) + (sat_pos_vel[0] - state[0])*(sat_pos_vel[1] - state[1])*(sat_pos_vel[4] - state[4])/pow(pow(sat_pos_vel[0] - state[0], 2) + pow(sat_pos_vel[1] - state[1], 2) + pow(sat_pos_vel[2] - state[2], 2), 3.0/2.0) + (sat_pos_vel[0] - state[0])*(sat_pos_vel[2] - state[2])*(sat_pos_vel[5] - state[5])/pow(pow(sat_pos_vel[0] - state[0], 2) + pow(sat_pos_vel[1] - state[1], 2) + pow(sat_pos_vel[2] - state[2], 2), 3.0/2.0) - (sat_pos_vel[3] - state[3])/sqrt(pow(sat_pos_vel[0] - state[0], 2) + pow(sat_pos_vel[1] - state[1], 2) + pow(sat_pos_vel[2] - state[2], 2));
   out_6608812959084349079[1] = (sat_pos_vel[0] - state[0])*(sat_pos_vel[1] - state[1])*(sat_pos_vel[3] - state[3])/pow(pow(sat_pos_vel[0] - state[0], 2) + pow(sat_pos_vel[1] - state[1], 2) + pow(sat_pos_vel[2] - state[2], 2), 3.0/2.0) + pow(sat_pos_vel[1] - state[1], 2)*(sat_pos_vel[4] - state[4])/pow(pow(sat_pos_vel[0] - state[0], 2) + pow(sat_pos_vel[1] - state[1], 2) + pow(sat_pos_vel[2] - state[2], 2), 3.0/2.0) + (sat_pos_vel[1] - state[1])*(sat_pos_vel[2] - state[2])*(sat_pos_vel[5] - state[5])/pow(pow(sat_pos_vel[0] - state[0], 2) + pow(sat_pos_vel[1] - state[1], 2) + pow(sat_pos_vel[2] - state[2], 2), 3.0/2.0) - (sat_pos_vel[4] - state[4])/sqrt(pow(sat_pos_vel[0] - state[0], 2) + pow(sat_pos_vel[1] - state[1], 2) + pow(sat_pos_vel[2] - state[2], 2));
   out_6608812959084349079[2] = (sat_pos_vel[0] - state[0])*(sat_pos_vel[2] - state[2])*(sat_pos_vel[3] - state[3])/pow(pow(sat_pos_vel[0] - state[0], 2) + pow(sat_pos_vel[1] - state[1], 2) + pow(sat_pos_vel[2] - state[2], 2), 3.0/2.0) + (sat_pos_vel[1] - state[1])*(sat_pos_vel[2] - state[2])*(sat_pos_vel[4] - state[4])/pow(pow(sat_pos_vel[0] - state[0], 2) + pow(sat_pos_vel[1] - state[1], 2) + pow(sat_pos_vel[2] - state[2], 2), 3.0/2.0) + pow(sat_pos_vel[2] - state[2], 2)*(sat_pos_vel[5] - state[5])/pow(pow(sat_pos_vel[0] - state[0], 2) + pow(sat_pos_vel[1] - state[1], 2) + pow(sat_pos_vel[2] - state[2], 2), 3.0/2.0) - (sat_pos_vel[5] - state[5])/sqrt(pow(sat_pos_vel[0] - state[0], 2) + pow(sat_pos_vel[1] - state[1], 2) + pow(sat_pos_vel[2] - state[2], 2));
   out_6608812959084349079[3] = -(sat_pos_vel[0] - state[0])/sqrt(pow(sat_pos_vel[0] - state[0], 2) + pow(sat_pos_vel[1] - state[1], 2) + pow(sat_pos_vel[2] - state[2], 2));
   out_6608812959084349079[4] = -(sat_pos_vel[1] - state[1])/sqrt(pow(sat_pos_vel[0] - state[0], 2) + pow(sat_pos_vel[1] - state[1], 2) + pow(sat_pos_vel[2] - state[2], 2));
   out_6608812959084349079[5] = -(sat_pos_vel[2] - state[2])/sqrt(pow(sat_pos_vel[0] - state[0], 2) + pow(sat_pos_vel[1] - state[1], 2) + pow(sat_pos_vel[2] - state[2], 2));
   out_6608812959084349079[6] = 0;
   out_6608812959084349079[7] = 1;
   out_6608812959084349079[8] = 0;
   out_6608812959084349079[9] = 0;
   out_6608812959084349079[10] = 0;
}
void h_21(double *state, double *sat_pos_vel, double *out_6155538606744170964) {
   out_6155538606744170964[0] = (sat_pos_vel[0] - state[0])*(sat_pos_vel[3] - state[3])/sqrt(pow(sat_pos_vel[0] - state[0], 2) + pow(sat_pos_vel[1] - state[1], 2) + pow(sat_pos_vel[2] - state[2], 2)) + (sat_pos_vel[1] - state[1])*(sat_pos_vel[4] - state[4])/sqrt(pow(sat_pos_vel[0] - state[0], 2) + pow(sat_pos_vel[1] - state[1], 2) + pow(sat_pos_vel[2] - state[2], 2)) + (sat_pos_vel[2] - state[2])*(sat_pos_vel[5] - state[5])/sqrt(pow(sat_pos_vel[0] - state[0], 2) + pow(sat_pos_vel[1] - state[1], 2) + pow(sat_pos_vel[2] - state[2], 2)) + state[7];
}
void H_21(double *state, double *sat_pos_vel, double *out_6608812959084349079) {
   out_6608812959084349079[0] = pow(sat_pos_vel[0] - state[0], 2)*(sat_pos_vel[3] - state[3])/pow(pow(sat_pos_vel[0] - state[0], 2) + pow(sat_pos_vel[1] - state[1], 2) + pow(sat_pos_vel[2] - state[2], 2), 3.0/2.0) + (sat_pos_vel[0] - state[0])*(sat_pos_vel[1] - state[1])*(sat_pos_vel[4] - state[4])/pow(pow(sat_pos_vel[0] - state[0], 2) + pow(sat_pos_vel[1] - state[1], 2) + pow(sat_pos_vel[2] - state[2], 2), 3.0/2.0) + (sat_pos_vel[0] - state[0])*(sat_pos_vel[2] - state[2])*(sat_pos_vel[5] - state[5])/pow(pow(sat_pos_vel[0] - state[0], 2) + pow(sat_pos_vel[1] - state[1], 2) + pow(sat_pos_vel[2] - state[2], 2), 3.0/2.0) - (sat_pos_vel[3] - state[3])/sqrt(pow(sat_pos_vel[0] - state[0], 2) + pow(sat_pos_vel[1] - state[1], 2) + pow(sat_pos_vel[2] - state[2], 2));
   out_6608812959084349079[1] = (sat_pos_vel[0] - state[0])*(sat_pos_vel[1] - state[1])*(sat_pos_vel[3] - state[3])/pow(pow(sat_pos_vel[0] - state[0], 2) + pow(sat_pos_vel[1] - state[1], 2) + pow(sat_pos_vel[2] - state[2], 2), 3.0/2.0) + pow(sat_pos_vel[1] - state[1], 2)*(sat_pos_vel[4] - state[4])/pow(pow(sat_pos_vel[0] - state[0], 2) + pow(sat_pos_vel[1] - state[1], 2) + pow(sat_pos_vel[2] - state[2], 2), 3.0/2.0) + (sat_pos_vel[1] - state[1])*(sat_pos_vel[2] - state[2])*(sat_pos_vel[5] - state[5])/pow(pow(sat_pos_vel[0] - state[0], 2) + pow(sat_pos_vel[1] - state[1], 2) + pow(sat_pos_vel[2] - state[2], 2), 3.0/2.0) - (sat_pos_vel[4] - state[4])/sqrt(pow(sat_pos_vel[0] - state[0], 2) + pow(sat_pos_vel[1] - state[1], 2) + pow(sat_pos_vel[2] - state[2], 2));
   out_6608812959084349079[2] = (sat_pos_vel[0] - state[0])*(sat_pos_vel[2] - state[2])*(sat_pos_vel[3] - state[3])/pow(pow(sat_pos_vel[0] - state[0], 2) + pow(sat_pos_vel[1] - state[1], 2) + pow(sat_pos_vel[2] - state[2], 2), 3.0/2.0) + (sat_pos_vel[1] - state[1])*(sat_pos_vel[2] - state[2])*(sat_pos_vel[4] - state[4])/pow(pow(sat_pos_vel[0] - state[0], 2) + pow(sat_pos_vel[1] - state[1], 2) + pow(sat_pos_vel[2] - state[2], 2), 3.0/2.0) + pow(sat_pos_vel[2] - state[2], 2)*(sat_pos_vel[5] - state[5])/pow(pow(sat_pos_vel[0] - state[0], 2) + pow(sat_pos_vel[1] - state[1], 2) + pow(sat_pos_vel[2] - state[2], 2), 3.0/2.0) - (sat_pos_vel[5] - state[5])/sqrt(pow(sat_pos_vel[0] - state[0], 2) + pow(sat_pos_vel[1] - state[1], 2) + pow(sat_pos_vel[2] - state[2], 2));
   out_6608812959084349079[3] = -(sat_pos_vel[0] - state[0])/sqrt(pow(sat_pos_vel[0] - state[0], 2) + pow(sat_pos_vel[1] - state[1], 2) + pow(sat_pos_vel[2] - state[2], 2));
   out_6608812959084349079[4] = -(sat_pos_vel[1] - state[1])/sqrt(pow(sat_pos_vel[0] - state[0], 2) + pow(sat_pos_vel[1] - state[1], 2) + pow(sat_pos_vel[2] - state[2], 2));
   out_6608812959084349079[5] = -(sat_pos_vel[2] - state[2])/sqrt(pow(sat_pos_vel[0] - state[0], 2) + pow(sat_pos_vel[1] - state[1], 2) + pow(sat_pos_vel[2] - state[2], 2));
   out_6608812959084349079[6] = 0;
   out_6608812959084349079[7] = 1;
   out_6608812959084349079[8] = 0;
   out_6608812959084349079[9] = 0;
   out_6608812959084349079[10] = 0;
}
#include <eigen3/Eigen/Dense>
#include <iostream>

typedef Eigen::Matrix<double, DIM, DIM, Eigen::RowMajor> DDM;
typedef Eigen::Matrix<double, EDIM, EDIM, Eigen::RowMajor> EEM;
typedef Eigen::Matrix<double, DIM, EDIM, Eigen::RowMajor> DEM;

void predict(double *in_x, double *in_P, double *in_Q, double dt) {
  typedef Eigen::Matrix<double, MEDIM, MEDIM, Eigen::RowMajor> RRM;

  double nx[DIM] = {0};
  double in_F[EDIM*EDIM] = {0};

  // functions from sympy
  f_fun(in_x, dt, nx);
  F_fun(in_x, dt, in_F);


  EEM F(in_F);
  EEM P(in_P);
  EEM Q(in_Q);

  RRM F_main = F.topLeftCorner(MEDIM, MEDIM);
  P.topLeftCorner(MEDIM, MEDIM) = (F_main * P.topLeftCorner(MEDIM, MEDIM)) * F_main.transpose();
  P.topRightCorner(MEDIM, EDIM - MEDIM) = F_main * P.topRightCorner(MEDIM, EDIM - MEDIM);
  P.bottomLeftCorner(EDIM - MEDIM, MEDIM) = P.bottomLeftCorner(EDIM - MEDIM, MEDIM) * F_main.transpose();

  P = P + dt*Q;

  // copy out state
  memcpy(in_x, nx, DIM * sizeof(double));
  memcpy(in_P, P.data(), EDIM * EDIM * sizeof(double));
}

// note: extra_args dim only correct when null space projecting
// otherwise 1
template <int ZDIM, int EADIM, bool MAHA_TEST>
void update(double *in_x, double *in_P, Hfun h_fun, Hfun H_fun, Hfun Hea_fun, double *in_z, double *in_R, double *in_ea, double MAHA_THRESHOLD) {
  typedef Eigen::Matrix<double, ZDIM, ZDIM, Eigen::RowMajor> ZZM;
  typedef Eigen::Matrix<double, ZDIM, DIM, Eigen::RowMajor> ZDM;
  typedef Eigen::Matrix<double, Eigen::Dynamic, EDIM, Eigen::RowMajor> XEM;
  //typedef Eigen::Matrix<double, EDIM, ZDIM, Eigen::RowMajor> EZM;
  typedef Eigen::Matrix<double, Eigen::Dynamic, 1> X1M;
  typedef Eigen::Matrix<double, Eigen::Dynamic, Eigen::Dynamic, Eigen::RowMajor> XXM;

  double in_hx[ZDIM] = {0};
  double in_H[ZDIM * DIM] = {0};
  double in_H_mod[EDIM * DIM] = {0};
  double delta_x[EDIM] = {0};
  double x_new[DIM] = {0};


  // state x, P
  Eigen::Matrix<double, ZDIM, 1> z(in_z);
  EEM P(in_P);
  ZZM pre_R(in_R);

  // functions from sympy
  h_fun(in_x, in_ea, in_hx);
  H_fun(in_x, in_ea, in_H);
  ZDM pre_H(in_H);

  // get y (y = z - hx)
  Eigen::Matrix<double, ZDIM, 1> pre_y(in_hx); pre_y = z - pre_y;
  X1M y; XXM H; XXM R;
  if (Hea_fun){
    typedef Eigen::Matrix<double, ZDIM, EADIM, Eigen::RowMajor> ZAM;
    double in_Hea[ZDIM * EADIM] = {0};
    Hea_fun(in_x, in_ea, in_Hea);
    ZAM Hea(in_Hea);
    XXM A = Hea.transpose().fullPivLu().kernel();


    y = A.transpose() * pre_y;
    H = A.transpose() * pre_H;
    R = A.transpose() * pre_R * A;
  } else {
    y = pre_y;
    H = pre_H;
    R = pre_R;
  }
  // get modified H
  H_mod_fun(in_x, in_H_mod);
  DEM H_mod(in_H_mod);
  XEM H_err = H * H_mod;

  // Do mahalobis distance test
  if (MAHA_TEST){
    XXM a = (H_err * P * H_err.transpose() + R).inverse();
    double maha_dist = y.transpose() * a * y;
    if (maha_dist > MAHA_THRESHOLD){
      R = 1.0e16 * R;
    }
  }

  // Outlier resilient weighting
  double weight = 1;//(1.5)/(1 + y.squaredNorm()/R.sum());

  // kalman gains and I_KH
  XXM S = ((H_err * P) * H_err.transpose()) + R/weight;
  XEM KT = S.fullPivLu().solve(H_err * P.transpose());
  //EZM K = KT.transpose(); TODO: WHY DOES THIS NOT COMPILE?
  //EZM K = S.fullPivLu().solve(H_err * P.transpose()).transpose();
  //std::cout << "Here is the matrix rot:\n" << K << std::endl;
  EEM I_KH = Eigen::Matrix<double, EDIM, EDIM>::Identity() - (KT.transpose() * H_err);

  // update state by injecting dx
  Eigen::Matrix<double, EDIM, 1> dx(delta_x);
  dx  = (KT.transpose() * y);
  memcpy(delta_x, dx.data(), EDIM * sizeof(double));
  err_fun(in_x, delta_x, x_new);
  Eigen::Matrix<double, DIM, 1> x(x_new);

  // update cov
  P = ((I_KH * P) * I_KH.transpose()) + ((KT.transpose() * R) * KT);

  // copy out state
  memcpy(in_x, x.data(), DIM * sizeof(double));
  memcpy(in_P, P.data(), EDIM * EDIM * sizeof(double));
  memcpy(in_z, y.data(), y.rows() * sizeof(double));
}




}
extern "C" {

void gnss_update_6(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea) {
  update<1, 3, 0>(in_x, in_P, h_6, H_6, NULL, in_z, in_R, in_ea, MAHA_THRESH_6);
}
void gnss_update_20(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea) {
  update<1, 3, 0>(in_x, in_P, h_20, H_20, NULL, in_z, in_R, in_ea, MAHA_THRESH_20);
}
void gnss_update_7(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea) {
  update<1, 3, 0>(in_x, in_P, h_7, H_7, NULL, in_z, in_R, in_ea, MAHA_THRESH_7);
}
void gnss_update_21(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea) {
  update<1, 3, 0>(in_x, in_P, h_21, H_21, NULL, in_z, in_R, in_ea, MAHA_THRESH_21);
}
void gnss_err_fun(double *nom_x, double *delta_x, double *out_3145840080673413003) {
  err_fun(nom_x, delta_x, out_3145840080673413003);
}
void gnss_inv_err_fun(double *nom_x, double *true_x, double *out_3428438875733987221) {
  inv_err_fun(nom_x, true_x, out_3428438875733987221);
}
void gnss_H_mod_fun(double *state, double *out_2257579711694838432) {
  H_mod_fun(state, out_2257579711694838432);
}
void gnss_f_fun(double *state, double dt, double *out_8601483131732566835) {
  f_fun(state,  dt, out_8601483131732566835);
}
void gnss_F_fun(double *state, double dt, double *out_5971812486365823106) {
  F_fun(state,  dt, out_5971812486365823106);
}
void gnss_h_6(double *state, double *sat_pos, double *out_7693034676994808719) {
  h_6(state, sat_pos, out_7693034676994808719);
}
void gnss_H_6(double *state, double *sat_pos, double *out_99200281147930517) {
  H_6(state, sat_pos, out_99200281147930517);
}
void gnss_h_20(double *state, double *sat_pos, double *out_5657847206602302977) {
  h_20(state, sat_pos, out_5657847206602302977);
}
void gnss_H_20(double *state, double *sat_pos, double *out_8788221274142427341) {
  H_20(state, sat_pos, out_8788221274142427341);
}
void gnss_h_7(double *state, double *sat_pos_vel, double *out_6155538606744170964) {
  h_7(state, sat_pos_vel, out_6155538606744170964);
}
void gnss_H_7(double *state, double *sat_pos_vel, double *out_6608812959084349079) {
  H_7(state, sat_pos_vel, out_6608812959084349079);
}
void gnss_h_21(double *state, double *sat_pos_vel, double *out_6155538606744170964) {
  h_21(state, sat_pos_vel, out_6155538606744170964);
}
void gnss_H_21(double *state, double *sat_pos_vel, double *out_6608812959084349079) {
  H_21(state, sat_pos_vel, out_6608812959084349079);
}
void gnss_predict(double *in_x, double *in_P, double *in_Q, double dt) {
  predict(in_x, in_P, in_Q, dt);
}
}

const EKF gnss = {
  .name = "gnss",
  .kinds = { 6, 20, 7, 21 },
  .feature_kinds = {  },
  .f_fun = gnss_f_fun,
  .F_fun = gnss_F_fun,
  .err_fun = gnss_err_fun,
  .inv_err_fun = gnss_inv_err_fun,
  .H_mod_fun = gnss_H_mod_fun,
  .predict = gnss_predict,
  .hs = {
    { 6, gnss_h_6 },
    { 20, gnss_h_20 },
    { 7, gnss_h_7 },
    { 21, gnss_h_21 },
  },
  .Hs = {
    { 6, gnss_H_6 },
    { 20, gnss_H_20 },
    { 7, gnss_H_7 },
    { 21, gnss_H_21 },
  },
  .updates = {
    { 6, gnss_update_6 },
    { 20, gnss_update_20 },
    { 7, gnss_update_7 },
    { 21, gnss_update_21 },
  },
  .Hes = {
  },
  .sets = {
  },
  .extra_routines = {
  },
};

ekf_init(gnss);
