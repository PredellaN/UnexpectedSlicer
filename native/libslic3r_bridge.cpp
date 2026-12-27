#include "libslic3r_bridge.h"

#include <atomic>
#include <cstdio>
#include <cstring>
#include <exception>
#include <string>

#include <boost/filesystem.hpp>

#include "libslic3r/libslic3r.h"
#include "libslic3r/libslic3r_version.h"
#include "libslic3r/BuildVolume.hpp"
#include "libslic3r/Config.hpp"
#include "libslic3r/Exception.hpp"
#include "libslic3r/FileReader.hpp"
#include "libslic3r/GCode/PostProcessor.hpp"
#include "libslic3r/Model.hpp"
#include "libslic3r/MultipleBeds.hpp"
#include "libslic3r/Preset.hpp"
#include "libslic3r/Print.hpp"
#include "libslic3r/Utils.hpp"
#include <arrange-wrapper/ModelArrange.hpp>

namespace {

void write_error(char* buf, size_t buf_size, const std::string& msg) {
    if (!buf || buf_size == 0)
        return;
    std::strncpy(buf, msg.c_str(), buf_size - 1);
    buf[buf_size - 1] = '\0';
}

void emit_log(us_log_cb cb, int level, const std::string& msg, void* user_data) {
    if (cb && !msg.empty())
        cb(level, msg.c_str(), user_data);
}

void emit_progress(us_progress_cb cb, int percent, const std::string& msg, void* user_data) {
    if (cb)
        cb(percent, msg.c_str(), user_data);
}

void update_instances_outside_state(Slic3r::Model& model, const Slic3r::DynamicPrintConfig& config) {
    const auto* bed_opt = config.option<Slic3r::ConfigOptionPoints>("bed_shape");
    if (!bed_opt)
        return;
    Slic3r::Pointfs bed_shape = bed_opt->values;
    Slic3r::BuildVolume build_volume(bed_shape, config.opt_float("max_print_height"));
    Slic3r::s_multiple_beds.update_build_volume(Slic3r::BoundingBoxf(bed_shape));
    model.update_print_volume_state(build_volume);
}

} // namespace

extern "C" {

US_API const char* us_get_version(void) {
    return SLIC3R_VERSION;
}

US_API int us_slice_3mf(
    const char* input_3mf,
    const char* output_gcode,
    const us_slice_options* options,
    us_progress_cb progress_cb,
    us_log_cb log_cb,
    void* user_data,
    char* error_buf,
    size_t error_buf_size
) {
    if (!input_3mf || !*input_3mf || !output_gcode || !*output_gcode) {
        write_error(error_buf, error_buf_size, "Input 3MF path and output G-code path must be non-empty.");
        return US_ERR_INVALID_ARG;
    }

    const bool dont_arrange = (options && options->struct_size >= sizeof(size_t) + sizeof(int))
        ? (options->dont_arrange != 0)
        : true;
    volatile int* cancel_flag = (options && options->struct_size >= sizeof(us_slice_options))
        ? options->cancel_flag
        : nullptr;

    try {
        if (!boost::filesystem::exists(input_3mf)) {
            write_error(error_buf, error_buf_size, std::string("Input 3MF file not found: ") + input_3mf);
            return US_ERR_FILE_NOT_FOUND;
        }

        emit_progress(progress_cb, 0, "Loading 3MF with libslic3r...", user_data);

        Slic3r::DynamicPrintConfig loaded_config;
        Slic3r::ConfigSubstitutionContext config_substitutions(
            Slic3r::ForwardCompatibilitySubstitutionRule::EnableSilent
        );
        boost::optional<Slic3r::Semver> generator_version;

        Slic3r::Model model;
        try {
            model = Slic3r::FileReader::load_model_with_config(
                input_3mf,
                &loaded_config,
                &config_substitutions,
                generator_version,
                Slic3r::FileReader::LoadAttribute::AddDefaultInstances
            );
        } catch (const std::exception& ex) {
            write_error(error_buf, error_buf_size, std::string("Failed to load 3MF: ") + ex.what());
            return US_ERR_LOAD_FAILED;
        }

        if (model.objects.empty()) {
            write_error(error_buf, error_buf_size, "3MF file contains no printable objects.");
            return US_ERR_PRINT_EMPTY;
        }

        if (!config_substitutions.substitutions.empty()) {
            for (const auto& subst : config_substitutions.substitutions) {
                emit_log(
                    log_cb,
                    US_LOG_WARNING,
                    std::string("Config substitution: ") + subst.opt_def->opt_key +
                        " = \"" + subst.old_value + "\" -> \"" + subst.new_value->serialize() + "\"",
                    user_data
                );
            }
        }

        Slic3r::DynamicPrintConfig print_config = std::move(loaded_config);
        print_config.normalize_fdm();

        auto* tech_opt = print_config.option<Slic3r::ConfigOptionEnum<Slic3r::PrinterTechnology>>("printer_technology", true);
        if (tech_opt->value == Slic3r::ptUnknown)
            tech_opt->value = Slic3r::ptFFF;
        if (tech_opt->value != Slic3r::ptFFF) {
            write_error(error_buf, error_buf_size, "Only FFF printers are supported by libslic3r bridge.");
            return US_ERR_UNSUPPORTED;
        }

        Slic3r::FullPrintConfig fff_defaults;
        fff_defaults.apply(print_config, true);
        print_config.apply(fff_defaults, true);

        std::string config_err = print_config.validate();
        if (!config_err.empty()) {
            write_error(error_buf, error_buf_size, std::string("Invalid configuration: ") + config_err);
            return US_ERR_CONFIG_INVALID;
        }

        // Match PrusaSlicer CLI default (ensure_on_bed=true): drop objects to Z=0.
        for (Slic3r::ModelObject* o : model.objects)
            o->ensure_on_bed();

        if (!dont_arrange) {
            const Slic3r::Vec2crd gap{ Slic3r::s_multiple_beds.get_bed_gap() };
            Slic3r::arr2::ArrangeBed bed = Slic3r::arr2::to_arrange_bed(Slic3r::get_bed_shape(print_config), gap);
            Slic3r::arr2::ArrangeSettings arrange_cfg;
            arrange_cfg.set_distance_from_objects(Slic3r::min_object_distance(print_config));
            Slic3r::arrange_objects(model, bed, arrange_cfg);
        }

        Slic3r::Print fff_print;
        fff_print.set_status_callback([progress_cb, log_cb, user_data](const Slic3r::PrintBase::SlicingStatus& s) {
            if (s.percent >= 0) {
                emit_progress(progress_cb, s.percent, s.text, user_data);
            } else if (!s.text.empty()) {
                emit_log(log_cb, US_LOG_INFO, s.text, user_data);
            }
        });

        if (cancel_flag) {
            fff_print.set_cancel_callback([cancel_flag]() {
                return *cancel_flag != 0;
            });
        }

        for (auto* mo : model.objects)
            fff_print.auto_assign_extruders(mo);

        update_instances_outside_state(model, print_config);

        Slic3r::MultipleBedsUtils::with_single_bed_model_fff(model, 0, [&fff_print, &model, &print_config]() {
            fff_print.apply(model, print_config);
        });

        std::string validate_err = fff_print.validate();
        if (!validate_err.empty()) {
            write_error(error_buf, error_buf_size, validate_err);
            return US_ERR_CONFIG_INVALID;
        }

        if (fff_print.empty()) {
            write_error(error_buf, error_buf_size, "Nothing to print: print volume is empty or objects are outside the build plate.");
            return US_ERR_PRINT_EMPTY;
        }

        if (cancel_flag && *cancel_flag != 0) {
            write_error(error_buf, error_buf_size, "Slicing cancelled.");
            return US_ERR_CANCELLED;
        }

        fff_print.process();

        if (cancel_flag && *cancel_flag != 0) {
            write_error(error_buf, error_buf_size, "Slicing cancelled.");
            return US_ERR_CANCELLED;
        }

        std::string requested_out(output_gcode);
        std::string outfile = fff_print.export_gcode(requested_out, nullptr, {});
        std::string outfile_final = fff_print.print_statistics().finalize_output_path(outfile);
        if (outfile != outfile_final) {
            if (Slic3r::rename_file(outfile, outfile_final)) {
                write_error(error_buf, error_buf_size, "Failed to finalize output G-code file.");
                return US_ERR_SLICE_FAILED;
            }
            outfile = outfile_final;
        }

        // Ensure the caller's exact output_gcode path exists if PlaceholderParser altered the name.
        if (outfile != requested_out && boost::filesystem::exists(outfile)) {
            if (Slic3r::rename_file(outfile, requested_out)) {
                write_error(error_buf, error_buf_size, "Failed to move G-code to requested output path.");
                return US_ERR_SLICE_FAILED;
            }
            outfile = requested_out;
        }

        Slic3r::run_post_process_scripts(outfile, fff_print.full_print_config());

        emit_progress(progress_cb, 100, "Slicing complete", user_data);
        emit_log(log_cb, US_LOG_INFO, std::string("Slicing result exported to ") + outfile, user_data);
        return US_OK;
    } catch (const Slic3r::CanceledException&) {
        write_error(error_buf, error_buf_size, "Slicing cancelled.");
        return US_ERR_CANCELLED;
    } catch (const std::exception& ex) {
        write_error(error_buf, error_buf_size, ex.what());
        return US_ERR_SLICE_FAILED;
    } catch (...) {
        write_error(error_buf, error_buf_size, "Unknown C++ exception during slicing.");
        return US_ERR_SLICE_FAILED;
    }
}

} // extern "C"
