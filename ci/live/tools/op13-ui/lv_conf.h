/* LVGL settings for op13-ui (LVGL v9, the commit in build.sh). Everything
 * not set here keeps LVGL's default (lv_conf_internal.h). */
#ifndef LV_CONF_H
#define LV_CONF_H

#define LV_COLOR_FORMAT_DEFAULT LV_COLOR_FORMAT_XRGB8888
#define LV_USE_STDLIB_MALLOC LV_STDLIB_CLIB
#define LV_USE_STDLIB_STRING LV_STDLIB_CLIB
#define LV_USE_STDLIB_SPRINTF LV_STDLIB_CLIB
#define LV_USE_OS LV_OS_NONE            /* LVGL is used from one thread only */
#define LV_DEF_REFR_PERIOD 33
#define LV_DPI_DEF 500                  /* the OnePlus 13 panel: about 510 dpi */
#define LV_USE_LOG 1
#define LV_LOG_LEVEL LV_LOG_LEVEL_WARN
#define LV_LOG_PRINTF 1
#define LV_USE_EVDEV 1
#define LV_USE_TINY_TTF 1               /* DejaVu Sans, built in: Cyrillic */
#define LV_TINY_TTF_FILE_SUPPORT 0
#define LV_TINY_TTF_CACHE_GLYPH_CNT 512
#define LV_FONT_MONTSERRAT_48 1         /* the keyboard's keys and symbols */
#define LV_FONT_DEFAULT &lv_font_montserrat_48
#define LV_USE_THEME_DEFAULT 1
#define LV_BUILD_EXAMPLES 0
#define LV_BUILD_DEMOS 0
#define LV_USE_DEMO_WIDGETS 0

#endif
