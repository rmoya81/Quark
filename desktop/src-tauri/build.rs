fn main() {
    // The bundled Python core (scripts/build_core.py) lands in ../core-dist/quark-core. Make sure
    // the folder exists so `tauri dev` works without it (QUARK_CORE_COMMAND or `quark` on PATH
    // stand in for it then).
    let core = std::path::Path::new("../core-dist/quark-core");
    if !core.exists() {
        let _ = std::fs::create_dir_all(core);
        let _ = std::fs::write(core.join("README.txt"), "Built by desktop/scripts/build_core.py.\n");
    }
    tauri_build::build()
}
