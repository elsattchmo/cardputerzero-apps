// SPDX-License-Identifier: GPL-2.0
/* cpzvfb: virtual framebuffers that look exactly like cp0's LCD (320x170 RGB565, id panel-mipi-dbid); the CYD's top
 * screen uses one. Platform devices cpzvfb.0 .. cpzvfb.<count-1>; cpzs-slot finds cpzvfb.0's /dev/fbN through sysfs.
 * Memory is vmalloc'd and mmap-able. It starts as 320x170 and FBIOPUT_VSCREENINFO can switch it to 320x240 or 800x480
 * (see cpzvfb_modes.h); any other size is -EINVAL.
 */
#include <linux/fb.h>
#include <linux/mm.h>
#include <linux/module.h>
#include <linux/platform_device.h>
#include <linux/vmalloc.h>

#include "cpzvfb_modes.h"

#define SMEM CPZVFB_MAX_BYTES
#define MAXDEV 8

static unsigned int count = 1;
module_param(count, uint, 0444);
MODULE_PARM_DESC(count, "number of virtual framebuffers (1-8)");

static struct platform_device *devs[MAXDEV];

struct cpzvfb {
	u32 palette[16];
};

static const struct fb_fix_screeninfo cpzvfb_fix = {
	.id = "panel-mipi-dbid",
	.type = FB_TYPE_PACKED_PIXELS,
	.visual = FB_VISUAL_TRUECOLOR,
	.line_length = CPZVFB_DEFAULT_W * 2, /* the default mode; set_par keeps it right */
	.accel = FB_ACCEL_NONE,
};

static const struct fb_var_screeninfo cpzvfb_var = {
	.xres = CPZVFB_DEFAULT_W, .yres = CPZVFB_DEFAULT_H, .xres_virtual = CPZVFB_DEFAULT_W, .yres_virtual = CPZVFB_DEFAULT_H,
	.bits_per_pixel = 16,
	.red = { 11, 5, 0 }, .green = { 5, 6, 0 }, .blue = { 0, 5, 0 },
	.activate = FB_ACTIVATE_NOW,
	.height = -1, .width = -1,
	.vmode = FB_VMODE_NONINTERLACED,
};

/* Only the listed modes exist; anything else is refused. */
static int cpzvfb_check_var(struct fb_var_screeninfo *var, struct fb_info *info)
{
	int m = cpzvfb_find_mode(var->xres, var->yres);
	u32 act = var->activate; /* fb_set_var still needs the caller's FB_ACTIVATE_TEST/ALL */

	if (m < 0)
		return -EINVAL;
	*var = cpzvfb_var;
	var->activate = act;
	var->xres = var->xres_virtual = cpzvfb_modes[m].w;
	var->yres = var->yres_virtual = cpzvfb_modes[m].h;
	return 0;
}

static int cpzvfb_set_par(struct fb_info *info)
{
	info->fix.line_length = info->var.xres * 2;
	return 0;
}

/* The pseudo palette fbcon and imageblit use for truecolor. */
static int cpzvfb_setcolreg(unsigned int regno, unsigned int red, unsigned int green, unsigned int blue,
			    unsigned int transp, struct fb_info *info)
{
	if (regno >= 16)
		return -EINVAL;
	((u32 *)info->pseudo_palette)[regno] = ((red >> 11) << 11) | ((green >> 10) << 5) | (blue >> 11);
	return 0;
}

static int cpzvfb_mmap(struct fb_info *info, struct vm_area_struct *vma)
{
	return remap_vmalloc_range(vma, info->screen_buffer, vma->vm_pgoff);
}

/* A virtual screen has nothing to blank or pan: accept the calls apps make anyway (FBIOBLANK, FBIOPAN_DISPLAY) */
static int cpzvfb_blank(int blank, struct fb_info *info)
{
	return 0;
}

static int cpzvfb_pan_display(struct fb_var_screeninfo *var, struct fb_info *info)
{
	return var->xoffset || var->yoffset ? -EINVAL : 0;
}

static const struct fb_ops cpzvfb_ops = {
	.owner = THIS_MODULE,
	__FB_DEFAULT_SYSMEM_OPS_RDWR,
	__FB_DEFAULT_SYSMEM_OPS_DRAW,
	.fb_mmap = cpzvfb_mmap,
	.fb_check_var = cpzvfb_check_var,
	.fb_set_par = cpzvfb_set_par,
	.fb_setcolreg = cpzvfb_setcolreg,
	.fb_blank = cpzvfb_blank,
	.fb_pan_display = cpzvfb_pan_display,
};

static int cpzvfb_probe(struct platform_device *pdev)
{
	struct fb_info *info;
	struct cpzvfb *par;
	int ret;

	info = framebuffer_alloc(sizeof(*par), &pdev->dev);
	if (!info)
		return -ENOMEM;
	par = info->par;
	info->screen_buffer = vmalloc_user(PAGE_ALIGN(SMEM));
	if (!info->screen_buffer) {
		ret = -ENOMEM;
		goto err_rel;
	}
	info->fbops = &cpzvfb_ops;
	info->fix = cpzvfb_fix;
	info->var = cpzvfb_var;
	info->screen_size = PAGE_ALIGN(SMEM);
	info->fix.smem_len = info->screen_size;
	info->pseudo_palette = par->palette;
	info->flags = FBINFO_VIRTFB;
	ret = register_framebuffer(info);
	if (ret)
		goto err_free;
	platform_set_drvdata(pdev, info);
	fb_info(info, "cpzvfb.%d %dx%d virtual screen\n", pdev->id, info->var.xres, info->var.yres);
	return 0;

err_free:
	vfree(info->screen_buffer);
err_rel:
	framebuffer_release(info);
	return ret;
}

static void cpzvfb_remove(struct platform_device *pdev)
{
	struct fb_info *info = platform_get_drvdata(pdev);

	unregister_framebuffer(info);
	vfree(info->screen_buffer);
	framebuffer_release(info);
}

static struct platform_driver cpzvfb_driver = {
	.probe = cpzvfb_probe,
	.remove = cpzvfb_remove,
	.driver = { .name = "cpzvfb" },
};

static void cpzvfb_unregister_devs(void)
{
	int i;

	for (i = 0; i < MAXDEV; i++) {
		if (devs[i])
			platform_device_unregister(devs[i]);
		devs[i] = NULL;
	}
}

static int __init cpzvfb_init(void)
{
	int i, ret;

	if (count < 1 || count > MAXDEV)
		return -EINVAL;
	ret = platform_driver_register(&cpzvfb_driver);
	if (ret)
		return ret;
	for (i = 0; i < (int)count; i++) {
		devs[i] = platform_device_register_simple("cpzvfb", i, NULL, 0);
		if (IS_ERR(devs[i])) {
			ret = PTR_ERR(devs[i]);
			devs[i] = NULL;
			cpzvfb_unregister_devs();
			platform_driver_unregister(&cpzvfb_driver);
			return ret;
		}
	}
	return 0;
}

static void __exit cpzvfb_exit(void)
{
	cpzvfb_unregister_devs();
	platform_driver_unregister(&cpzvfb_driver);
}

module_init(cpzvfb_init);
module_exit(cpzvfb_exit);
MODULE_DESCRIPTION("CardputerZero virtual screens (fb0-shaped framebuffers for the CYD top screen)");
MODULE_LICENSE("GPL");
