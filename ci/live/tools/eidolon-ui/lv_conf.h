/* LVGL settings for eidolon-ui (LVGL v9, the commit in build.sh). Everything
 * not set here keeps LVGL's default (lv_conf_internal.h). */
#ifndef LV_CONF_H
#define LV_CONF_H

#define LV_COLOR_FORMAT_DEFAULT LV_COLOR_FORMAT_XRGB8888
#define LV_USE_STDLIB_MALLOC LV_STDLIB_CLIB
#define LV_USE_STDLIB_STRING LV_STDLIB_CLIB
#define LV_USE_STDLIB_SPRINTF LV_STDLIB_CLIB
/* The LVGL API is called from one thread; drawing is shared by 4 threads
 * (the panel is 1440x3168 and there is no GPU here). */
#define LV_USE_OS LV_OS_PTHREAD
#define LV_DRAW_SW_DRAW_UNIT_CNT 4
#define LV_DRAW_THREAD_STACK_SIZE (64 * 1024)
#define LV_DEF_REFR_PERIOD 16
#define LV_DPI_DEF 500                  /* the OnePlus 13 panel: about 510 dpi */
#define LV_DRAW_SW_SHADOW_CACHE_SIZE 64
#define LV_DRAW_SW_CIRCLE_CACHE_SIZE 16
#define LV_USE_LOG 1
#define LV_LOG_LEVEL LV_LOG_LEVEL_WARN
#define LV_LOG_PRINTF 1
#define LV_USE_EVDEV 0  // eidolon-ui reads touch itself (see touch_thread)
#define LV_USE_TINY_TTF 1               /* Roboto and Material Icons, built in */
#define LV_TINY_TTF_FILE_SUPPORT 0
#define LV_TINY_TTF_CACHE_GLYPH_CNT 1024   /* many sizes; a miss re-renders a big glyph */
#define LV_FONT_MONTSERRAT_14 1
#define LV_FONT_DEFAULT &lv_font_montserrat_14
#define LV_USE_THEME_DEFAULT 1
#define LV_BUILD_EXAMPLES 0
#define LV_BUILD_DEMOS 0
#define LV_USE_DEMO_WIDGETS 0

#endif
