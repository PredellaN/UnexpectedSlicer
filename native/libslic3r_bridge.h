#ifndef UNEXPECTEDSLICER_LIBSLIC3R_BRIDGE_H
#define UNEXPECTEDSLICER_LIBSLIC3R_BRIDGE_H

#include <stddef.h>

#ifdef _WIN32
  #ifdef US_BRIDGE_EXPORTS
    #define US_API __declspec(dllexport)
  #else
    #define US_API __declspec(dllimport)
  #endif
#else
  #define US_API __attribute__((visibility("default")))
#endif

#ifdef __cplusplus
extern "C" {
#endif

typedef enum us_status_code {
    US_OK = 0,
    US_ERR_INVALID_ARG = 1,
    US_ERR_FILE_NOT_FOUND = 2,
    US_ERR_LOAD_FAILED = 3,
    US_ERR_CONFIG_INVALID = 4,
    US_ERR_PRINT_EMPTY = 5,
    US_ERR_CANCELLED = 6,
    US_ERR_SLICE_FAILED = 7,
    US_ERR_UNSUPPORTED = 8
} us_status_code;

typedef enum us_log_level {
    US_LOG_INFO = 0,
    US_LOG_WARNING = 1,
    US_LOG_ERROR = 2
} us_log_level;

typedef void (*us_progress_cb)(int percent, const char* message, void* user_data);
typedef void (*us_log_cb)(int level, const char* message, void* user_data);

typedef struct us_slice_options {
    size_t struct_size;
    int dont_arrange;
    volatile int* cancel_flag;
} us_slice_options;

/* Returns the linked PrusaSlicer/libslic3r version string (e.g. "2.9.8"). */
US_API const char* us_get_version(void);

/*
 * Slices a .3mf project file directly using libslic3r into output_gcode.
 * Returns US_OK (0) on success, or a non-zero us_status_code on error.
 * On failure, a human-readable message is written to error_buf (if non-null).
 */
US_API int us_slice_3mf(
    const char* input_3mf,
    const char* output_gcode,
    const us_slice_options* options,
    us_progress_cb progress_cb,
    us_log_cb log_cb,
    void* user_data,
    char* error_buf,
    size_t error_buf_size
);

#ifdef __cplusplus
}
#endif

#endif /* UNEXPECTEDSLICER_LIBSLIC3R_BRIDGE_H */
