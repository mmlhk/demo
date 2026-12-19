/* SPDX-License-Identifier: GPL-2.0 */
/*
 * jty_nt36523_hs_panda_jty_fhd_45pin_1036.h
 *
 * Panel (LCM) driver for K10 / MT6765 (k62v1_64_bsp, Linux 4.19.127).
 * Reconstructed 1:1 from the stock vmlinux image (see work/recon/re/REPORT.md §1);
 * every constant below was read out of the stock image, nothing is guessed.
 *
 * Stock symbols (VA = 0xffffff8008080000 + file offset):
 *   lcm_set_util_funcs      0xffffff80087271c4   lcm_init_lcm          0xffffff80087272bc
 *   lcm_get_params          0xffffff80087271f8   lcm_suspend           0xffffff8008727348
 *   lcm_init_power          0xffffff80087273a8   lcm_resume            0xffffff8008727390
 *   lcm_suspend_power       0xffffff800872746c   push_table            0xffffff8008727a90
 *   lcm_resume_power        0xffffff8008727558   lcm_set_gpio_output   0xffffff8008727958
 *   lcm_pinctrl_dev_probe   0xffffff80087275fc   lcm_pinctrl_init      0xffffff8009471070
 *   struct LCM_DRIVER       0xffffff8009684b78   init table            0xffffff8009684cc0 (6 x 0x48)
 *   struct platform_driver  0xffffff8009684a98   suspend table         0xffffff8009684e70 (5 x 0x48)
 */

#ifndef __JTY_NT36523_HS_PANDA_JTY_FHD_45PIN_1036_H__
#define __JTY_NT36523_HS_PANDA_JTY_FHD_45PIN_1036_H__

/* ---- identity (stock .rodata string @ file 0x1191372) ------------------- */
#define LCM_NAME	"jty_nt36523_hs_panda_jty_fhd_45pin_1036"

/* ---- geometry / timing (lcm_get_params @0xffffff80087271f8) ------------- */
#define FRAME_WIDTH		(1200)	/* params->width  @ +0x018 */
#define FRAME_HEIGHT		(2000)	/* params->height @ +0x01C */

#define LCM_DSI_VSA		(2)	/* +0x214 */
#define LCM_DSI_VBP		(8)	/* +0x218 */
#define LCM_DSI_VFP		(26)	/* +0x21C */
#define LCM_DSI_VAL		(2000)	/* +0x224 */
#define LCM_DSI_HSA		(10)	/* +0x228 */
#define LCM_DSI_HBP		(10)	/* +0x22C */
#define LCM_DSI_HFP		(10)	/* +0x230 */
#define LCM_DSI_HACT		(1200)	/* +0x238 */
#define LCM_DSI_PACKET_SIZE	(256)	/* +0x20C */
#define LCM_DSI_PLL_CLOCK	(510)	/* +0x29C */
#define LCM_DSI_SSC_DISABLE	(1)	/* +0x2B0 */
#define LCM_DSI_CONT_CLOCK	(1)	/* +0x2BC */

/* ---- command table entry (stock stride 0x48, push_table @0xffffff8008727a90)
 * { u32 cmd ; u8 count_or_delay ; u8 para_list[64] }  -> sizeof == 0x48
 */
struct LCM_setting_table {
	unsigned int cmd;
	unsigned char count;
	unsigned char para_list[64];
};

#define REGFLAG_DELAY	(0xFD)	/* count == mdelay() value in ms */
#define REGFLAG_SKIP	(0xFE)	/* push_table() silently skips this entry */

/* ---- pinctrl state names (byte-identical to stock dtbo_a.bin) ---------- */
#define LCM_STATE_POWER_HI	"state_lcm_power_output_high"
#define LCM_STATE_POWER_LO	"state_lcm_power_output_low"
#define LCM_STATE_RESET_HI	"state_lcm_reset_output_high"
#define LCM_STATE_RESET_LO	"state_lcm_reset_output_low"
#define LCM_STATE_VIO18_1_HI	"state_lcm_vio18_1_output_high"
#define LCM_STATE_VIO18_1_LO	"state_lcm_vio18_1_output_low"
#define LCM_STATE_VIO18_2_HI	"state_lcm_vio18_2_output_high"
#define LCM_STATE_VIO18_2_LO	"state_lcm_vio18_2_output_low"
#define LCM_STATE_VIO18_3_HI	"state_lcm_vio18_3_output_high"
#define LCM_STATE_VIO18_3_LO	"state_lcm_vio18_3_output_low"
#define LCM_STATE_EDP_HI	"state_lcm_edp_output_high"
#define LCM_STATE_EDP_LO	"state_lcm_edp_output_low"
#define LCM_STATE_TE_HI		"state_lcm_te_output_high"
#define LCM_STATE_TE_LO		"state_lcm_te_output_low"
#define LCM_STATE_ID_EN_HI	"state_lcm_id_en_output_high"
#define LCM_STATE_ID_EN_LO	"state_lcm_id_en_output_low"
#define LCM_STATE_GPIO88_HI	"state_lcm_gpio88_en_output_high"
#define LCM_STATE_GPIO88_LO	"state_lcm_gpio88_en_output_low"

/* ---- gpio ids accepted by lcm_set_gpio_output() (jump table @0xffffff8009045688) */
#define LCM_GPIO_RESET		(0xEE)
#define LCM_GPIO_GPIO88_EN	(0xF6)
#define LCM_GPIO_ID_EN		(0xF7)
#define LCM_GPIO_TE		(0xF8)
#define LCM_GPIO_EDP		(0xF9)
#define LCM_GPIO_VIO18_ALL	(0xFE)	/* drives VIO18_1 + VIO18_2 + VIO18_3 together */
#define LCM_GPIO_POWER		(0xFF)
/* 0xFA..0xFD are accepted and ignored (stock jump table -> plain return) */

/* ---- platform driver (stock struct platform_driver @0xffffff8009684a98) - */
#define LCM_PINCTRL_DRV_NAME	"lcm_pinctrl"
#define LCM_PINCTRL_COMPATIBLE	"mediatek,lcm_pinctrl"

#endif /* __JTY_NT36523_HS_PANDA_JTY_FHD_45PIN_1036_H__ */
