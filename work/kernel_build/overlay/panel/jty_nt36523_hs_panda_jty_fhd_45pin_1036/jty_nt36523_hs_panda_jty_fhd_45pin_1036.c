/* SPDX-License-Identifier: GPL-2.0 */
/*
 * jty_nt36523_hs_panda_jty_fhd_45pin_1036.c
 *
 * Panel (LCM) driver for K10 / MT6765 (k62v1_64_bsp, Linux 4.19.127, Android 11).
 *
 * This file is a *reconstruction from the stock vmlinux* (work/recon/re/REPORT.md §1,
 * disassembly in work/recon/re/disasm/panel_lcm_driver.txt, raw tables in
 * work/recon/re/extracted/).  Every callback, parameter value, command-table entry,
 * pinctrl state name, power sequence and delay below was read out of the stock
 * image; the layout of the command table entry (stride 0x48) is enforced at build
 * time with BUILD_BUG_ON().
 *
 * Notable facts about the stock driver (all verified in the disassembly):
 *   - only 9 LCM_DRIVER callbacks are non-NULL (no compare_id / set_backlight /
 *     update / esd / ata / aod / switch_mode); the backlight is provided by the
 *     MTK LED driver ("lcd-backlight"), not by this driver;
 *   - the panel bias rails are driven by the VIO18_1/2/3 pinctrl states, not by a
 *     regulator (the stock display_bias_* stubs are empty and are NOT redefined
 *     here: drivers/misc/mediatek/lcm/lcm_pmic.c already exports those symbols);
 *   - init only sends FF 10 / 11 (sleep out) / 29 (display on): this is an incell
 *     panel, the DDIC initialisation itself is done by the touch IC over SPI.
 */

#define LOG_TAG "LCM"

#include <linux/kernel.h>
#include <linux/string.h>
#include <linux/module.h>
#include <linux/platform_device.h>
#include <linux/pinctrl/consumer.h>
#include <linux/of.h>
#include <linux/build_bug.h>

#include "lcm_drv.h"
#include "jty_nt36523_hs_panda_jty_fhd_45pin_1036.h"

static struct LCM_UTIL_FUNCS lcm_util;

#define MDELAY(n)		(lcm_util.mdelay(n))
#define dsi_set_cmdq_V2(cmd, count, ppara, force_update) \
	lcm_util.dsi_set_cmdq_V2(cmd, count, ppara, force_update)

/* ---- pinctrl handles (stock .bss slots, base 0xffffff800991f000) -------- */
static struct pinctrl *lcm_pinctrl;			/* +0xD18 */
static struct pinctrl_state *st_power_hi, *st_power_lo;	/* +0xD20 / +0xD28 */
static struct pinctrl_state *st_edp_hi, *st_edp_lo;	/* +0xD30 / +0xD38 */
static struct pinctrl_state *st_reset_hi, *st_reset_lo;	/* +0xD40 / +0xD48 */
static struct pinctrl_state *st_vio1_hi, *st_vio1_lo;	/* +0xD50 / +0xD58 */
static struct pinctrl_state *st_vio2_hi, *st_vio2_lo;	/* +0xD60 / +0xD68 */
static struct pinctrl_state *st_vio3_hi, *st_vio3_lo;	/* +0xD70 / +0xD78 */
static struct pinctrl_state *st_te_hi, *st_te_lo;		/* +0xD80 / +0xD88 */
static struct pinctrl_state *st_id_hi, *st_id_lo;		/* +0xD90 / +0xD98 */
static struct pinctrl_state *st_gpio88_hi, *st_gpio88_lo;	/* +0xDA0 / +0xDA8 */

/* ---- command tables (verbatim from extracted/lcm_*_table.bin) ----------- */
static struct LCM_setting_table lcm_initialization_setting[] = {
	{0xFF, 1, {0x10}},		/* DDIC page select -> page 0x10 */
	{0x11, 0, {}},			/* DCS sleep out */
	{REGFLAG_DELAY, 200, {}},	/* mdelay(200) */
	{0x29, 0, {}},			/* DCS display on */
	{REGFLAG_DELAY, 50, {}},	/* mdelay(50) */
	{REGFLAG_SKIP, 0, {}},		/* skipped by push_table() */
};

static struct LCM_setting_table lcm_suspend_setting[] = {
	{0x28, 0, {}},			/* DCS display off */
	{0x10, 0, {}},			/* DCS sleep in */
	{REGFLAG_DELAY, 120, {}},	/* mdelay(120) */
	{0x4F, 1, {0x01}},		/* panel register 0x4F = 0x01 */
	{REGFLAG_DELAY, 120, {}},	/* mdelay(120) */
};

/* ---- push_table (stock @0xffffff8008727a90) ----------------------------- */
static void push_table(struct LCM_setting_table *table, unsigned int count)
{
	unsigned int i;

	/* stock entries are 0x48 bytes apart - keep the layout identical */
	BUILD_BUG_ON(sizeof(struct LCM_setting_table) != 0x48);

	for (i = 0; i < count; i++) {
		unsigned int cmd = table[i].cmd;

		if (cmd == REGFLAG_SKIP)
			continue;
		if (cmd == REGFLAG_DELAY) {
			MDELAY(table[i].count);
			continue;
		}
		dsi_set_cmdq_V2(cmd, table[i].count, table[i].para_list, 1);
	}
}

/* ---- lcm_set_gpio_output (stock @0xffffff8008727958) -------------------- */
static void lcm_set_gpio_output(unsigned int gpio, unsigned int output)
{
	struct pinctrl_state *hi, *lo;

	switch (gpio) {
	case LCM_GPIO_GPIO88_EN:
		hi = st_gpio88_hi; lo = st_gpio88_lo; break;
	case LCM_GPIO_ID_EN:
		hi = st_id_hi;     lo = st_id_lo;     break;
	case LCM_GPIO_TE:
		hi = st_te_hi;     lo = st_te_lo;     break;
	case LCM_GPIO_EDP:
		hi = st_edp_hi;    lo = st_edp_lo;    break;
	case LCM_GPIO_VIO18_ALL:
		if (output) {
			pinctrl_select_state(lcm_pinctrl, st_vio1_hi);
			pinctrl_select_state(lcm_pinctrl, st_vio2_hi);
			pinctrl_select_state(lcm_pinctrl, st_vio3_hi);
		} else {
			pinctrl_select_state(lcm_pinctrl, st_vio1_lo);
			pinctrl_select_state(lcm_pinctrl, st_vio2_lo);
			pinctrl_select_state(lcm_pinctrl, st_vio3_lo);
		}
		return;
	case LCM_GPIO_POWER:
		hi = st_power_hi;  lo = st_power_lo;  break;
	case LCM_GPIO_RESET:
		hi = st_reset_hi;  lo = st_reset_lo;  break;
	default:			/* 0xFA..0xFD and anything else: no-op */
		return;
	}
	pinctrl_select_state(lcm_pinctrl, output ? hi : lo);
}

/* ---- LCM callbacks ------------------------------------------------------ */
static void lcm_set_util_funcs(const struct LCM_UTIL_FUNCS *util)
{
	memcpy(&lcm_util, util, sizeof(struct LCM_UTIL_FUNCS));
}

static void lcm_get_params(struct LCM_PARAMS *params)
{
	memset(params, 0, sizeof(struct LCM_PARAMS));

	params->type = LCM_TYPE_DSI;
	params->width = FRAME_WIDTH;
	params->height = FRAME_HEIGHT;

	params->dsi.mode = BURST_VDO_MODE;
	params->dsi.VC_NUM = 0;
	params->dsi.LANE_NUM = LCM_FOUR_LANE;
	params->dsi.data_format.color_order = LCM_COLOR_ORDER_RGB;
	params->dsi.data_format.trans_seq = LCM_DSI_TRANS_SEQ_MSB_FIRST;
	params->dsi.data_format.padding = LCM_DSI_PADDING_ON_LSB;
	params->dsi.data_format.format = LCM_DSI_FORMAT_RGB888;
	params->dsi.PS = LCM_PACKED_PS_24BIT_RGB888;
	params->dsi.packet_size = LCM_DSI_PACKET_SIZE;

	params->dsi.vertical_sync_active = LCM_DSI_VSA;
	params->dsi.vertical_backporch = LCM_DSI_VBP;
	params->dsi.vertical_frontporch = LCM_DSI_VFP;
	params->dsi.vertical_active_line = LCM_DSI_VAL;
	params->dsi.horizontal_sync_active = LCM_DSI_HSA;
	params->dsi.horizontal_backporch = LCM_DSI_HBP;
	params->dsi.horizontal_frontporch = LCM_DSI_HFP;
	params->dsi.horizontal_active_pixel = LCM_DSI_HACT;
	/* horizontal_blanking_pixel / horizontal_bllp stay 0 */

	params->dsi.PLL_CLOCK = LCM_DSI_PLL_CLOCK;
	params->dsi.ssc_disable = LCM_DSI_SSC_DISABLE;
	params->dsi.ssc_range = 0;
	params->dsi.cont_clock = LCM_DSI_CONT_CLOCK;
	/* physical_width/height(_um), density, esd_check_enable, lfr_*, dfps_*
	 * are all left at 0 in the stock image
	 */
}

static void lcm_init_power(void)
{
	printk(KERN_ALERT "3[Kernel/LCM] lcm_init_power() enter\n");

	pinctrl_select_state(lcm_pinctrl, st_id_hi);
	pinctrl_select_state(lcm_pinctrl, st_gpio88_hi);
	pinctrl_select_state(lcm_pinctrl, st_edp_lo);
	pinctrl_select_state(lcm_pinctrl, st_power_lo);
	MDELAY(10);
	pinctrl_select_state(lcm_pinctrl, st_power_hi);
	pinctrl_select_state(lcm_pinctrl, st_edp_hi);
	pinctrl_select_state(lcm_pinctrl, st_te_hi);
	MDELAY(20);
	lcm_set_gpio_output(LCM_GPIO_VIO18_ALL, 1);
}

static void lcm_suspend_power(void)
{
	printk(KERN_ALERT "3[Kernel/LCM] lcm_suspend_power() enter\n");

	pinctrl_select_state(lcm_pinctrl, st_reset_lo);
	MDELAY(10);
	pinctrl_select_state(lcm_pinctrl, st_edp_lo);
	pinctrl_select_state(lcm_pinctrl, st_power_lo);
	MDELAY(20);
	lcm_set_gpio_output(LCM_GPIO_VIO18_ALL, 0);
	pinctrl_select_state(lcm_pinctrl, st_te_lo);
	MDELAY(20);
	pinctrl_select_state(lcm_pinctrl, st_id_lo);
	pinctrl_select_state(lcm_pinctrl, st_gpio88_lo);
	MDELAY(10);
	pinctrl_select_state(lcm_pinctrl, st_reset_lo);
	MDELAY(10);
}

static void lcm_resume_power(void)
{
	printk(KERN_ALERT "3[Kernel/LCM] lcm_resume_power() enter\n");

	pinctrl_select_state(lcm_pinctrl, st_id_hi);
	pinctrl_select_state(lcm_pinctrl, st_gpio88_hi);
	MDELAY(20);
	pinctrl_select_state(lcm_pinctrl, st_power_hi);
	pinctrl_select_state(lcm_pinctrl, st_edp_hi);
	pinctrl_select_state(lcm_pinctrl, st_te_hi);
	MDELAY(15);
	lcm_set_gpio_output(LCM_GPIO_VIO18_ALL, 1);
}

static void lcm_init_lcm(void)
{
	pinctrl_select_state(lcm_pinctrl, st_reset_hi);
	MDELAY(10);
	pinctrl_select_state(lcm_pinctrl, st_reset_lo);
	MDELAY(10);
	pinctrl_select_state(lcm_pinctrl, st_reset_hi);
	MDELAY(30);
	push_table(lcm_initialization_setting,
		   sizeof(lcm_initialization_setting) / sizeof(struct LCM_setting_table));
}

static void lcm_suspend(void)
{
	push_table(lcm_suspend_setting,
		   sizeof(lcm_suspend_setting) / sizeof(struct LCM_setting_table));
	pinctrl_select_state(lcm_pinctrl, st_reset_lo);
	MDELAY(10);
}

static void lcm_resume(void)
{
	lcm_init_lcm();
}

/* ---- pinctrl probe (stock @0xffffff80087275fc) -------------------------- */
/*
 * The stock probe stores every lookup result and, on the first failure, prints
 * one message and returns 0 (the remaining lookups are skipped).  The error
 * strings below are byte-identical to the stock .rodata strings, including the
 * copy/paste leftovers ("sound_pinctrl", "bambool", the missing "state_" prefix
 * on the VIO18 messages).
 */
static int lcm_pinctrl_dev_probe(struct platform_device *pdev)
{
	lcm_pinctrl = devm_pinctrl_get(&pdev->dev);
	if (IS_ERR(lcm_pinctrl)) {
		printk("fwq Cannot find sound_pinctrl!\n");
		return 0;
	}

	st_power_hi = pinctrl_lookup_state(lcm_pinctrl, LCM_STATE_POWER_HI);
	if (IS_ERR(st_power_hi)) {
		printk("fwq Cannot find lcm pinctrl state_lcm_power_output_high!\n");
		return 0;
	}
	st_power_lo = pinctrl_lookup_state(lcm_pinctrl, LCM_STATE_POWER_LO);
	if (IS_ERR(st_power_lo)) {
		printk("fwq Cannot find lcm pinctrl state_lcm_power_output_low!\n");
		return 0;
	}
	st_reset_hi = pinctrl_lookup_state(lcm_pinctrl, LCM_STATE_RESET_HI);
	if (IS_ERR(st_reset_hi)) {
		printk("fwq Cannot find lcm pinctrl state_lcm_reset_output_high!\n");
		return 0;
	}
	st_reset_lo = pinctrl_lookup_state(lcm_pinctrl, LCM_STATE_RESET_LO);
	if (IS_ERR(st_reset_lo)) {
		printk("fwq Cannot find lcm pinctrl state_lcm_reset_output_low!\n");
		return 0;
	}
	st_vio1_hi = pinctrl_lookup_state(lcm_pinctrl, LCM_STATE_VIO18_1_HI);
	if (IS_ERR(st_vio1_hi)) {
		printk("fwq Cannot find lcm pinctrl lcm_vio18_1_output_high!\n");
		return 0;
	}
	st_vio1_lo = pinctrl_lookup_state(lcm_pinctrl, LCM_STATE_VIO18_1_LO);
	if (IS_ERR(st_vio1_lo)) {
		printk("fwq Cannot find lcm pinctrl lcm_vio18_1_output_low!\n");
		return 0;
	}
	st_vio2_hi = pinctrl_lookup_state(lcm_pinctrl, LCM_STATE_VIO18_2_HI);
	if (IS_ERR(st_vio2_hi)) {
		printk("fwq Cannot find lcm pinctrl lcm_vio18_2_output_high!\n");
		return 0;
	}
	st_vio2_lo = pinctrl_lookup_state(lcm_pinctrl, LCM_STATE_VIO18_2_LO);
	if (IS_ERR(st_vio2_lo)) {
		printk("fwq Cannot find lcm pinctrl lcm_vio18_2_output_low!\n");
		return 0;
	}
	st_vio3_hi = pinctrl_lookup_state(lcm_pinctrl, LCM_STATE_VIO18_3_HI);
	if (IS_ERR(st_vio3_hi)) {
		printk("fwq Cannot find lcm pinctrl lcm_vio18_3_output_high!\n");
		return 0;
	}
	st_vio3_lo = pinctrl_lookup_state(lcm_pinctrl, LCM_STATE_VIO18_3_LO);
	if (IS_ERR(st_vio3_lo)) {
		printk("fwq Cannot find lcm pinctrl lcm_vio18_3_output_low!\n");
		return 0;
	}
	st_edp_hi = pinctrl_lookup_state(lcm_pinctrl, LCM_STATE_EDP_HI);
	if (IS_ERR(st_edp_hi)) {
		printk("bambool Cannot find lcm pinctrl state_lcm_edp_output_high!\n");
		return 0;
	}
	st_edp_lo = pinctrl_lookup_state(lcm_pinctrl, LCM_STATE_EDP_LO);
	if (IS_ERR(st_edp_lo)) {
		printk("bambool Cannot find lcm pinctrl state_lcm_edp_output_low!\n");
		return 0;
	}
	st_te_hi = pinctrl_lookup_state(lcm_pinctrl, LCM_STATE_TE_HI);
	if (IS_ERR(st_te_hi)) {
		printk("bambool Cannot find lcm pinctrl state_lcm_te_output_high!\n");
		return 0;
	}
	st_te_lo = pinctrl_lookup_state(lcm_pinctrl, LCM_STATE_TE_LO);
	if (IS_ERR(st_te_lo)) {
		printk("bambool Cannot find lcm pinctrl state_lcm_te_output_low!\n");
		return 0;
	}
	st_id_hi = pinctrl_lookup_state(lcm_pinctrl, LCM_STATE_ID_EN_HI);
	if (IS_ERR(st_id_hi)) {
		printk("bambool Cannot find lcm pinctrl state_lcm_id_en_output_high!\n");
		return 0;
	}
	st_id_lo = pinctrl_lookup_state(lcm_pinctrl, LCM_STATE_ID_EN_LO);
	if (IS_ERR(st_id_lo)) {
		printk("bambool Cannot find lcm pinctrl state_lcm_id_en_output_low!\n");
		return 0;
	}
	st_gpio88_hi = pinctrl_lookup_state(lcm_pinctrl, LCM_STATE_GPIO88_HI);
	if (IS_ERR(st_gpio88_hi)) {
		printk("bambool Cannot find lcm pinctrl state_lcm_gpio88_en_output_high!\n");
		return 0;
	}
	st_gpio88_lo = pinctrl_lookup_state(lcm_pinctrl, LCM_STATE_GPIO88_LO);
	if (IS_ERR(st_gpio88_lo)) {
		printk("bambool Cannot find lcm pinctrl state_lcm_gpio88_en_output_low!\n");
		return 0;
	}

	return 0;
}

static const struct of_device_id lcm_pinctrl_of_match[] = {
	{ .compatible = LCM_PINCTRL_COMPATIBLE },
	{ },
};

static struct platform_driver lcm_pinctrl_driver = {
	.probe = lcm_pinctrl_dev_probe,
	.driver = {
		.name = LCM_PINCTRL_DRV_NAME,
		.of_match_table = lcm_pinctrl_of_match,
	},
};

static int __init lcm_pinctrl_init(void)
{
	return platform_driver_register(&lcm_pinctrl_driver);
}
module_init(lcm_pinctrl_init);

/* ---- the driver object: exactly 9 non-NULL callbacks, like the stock one - */
/* (declared in drivers/misc/mediatek/lcm/mt65xx_lcm_list.h, referenced from
 *  lcm_driver_list[]; repeated here so this TU has a prototype of its own)
 */
extern struct LCM_DRIVER jty_nt36523_hs_panda_jty_fhd_45pin_1036_lcm_drv;

struct LCM_DRIVER jty_nt36523_hs_panda_jty_fhd_45pin_1036_lcm_drv = {
	.name = LCM_NAME,
	.set_util_funcs = lcm_set_util_funcs,
	.get_params = lcm_get_params,
	.init = lcm_init_lcm,
	.suspend = lcm_suspend,
	.resume = lcm_resume,
	.init_power = lcm_init_power,
	.suspend_power = lcm_suspend_power,
	.resume_power = lcm_resume_power,
	/* everything else (set_backlight / compare_id / update / esd_check /
	 * ata_check / aod / switch_mode / ...) is NULL in the stock image
	 */
};
