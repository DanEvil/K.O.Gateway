fn main() {
    println!("cargo:rerun-if-changed=installer/kogateway.ico");
    println!("cargo:rerun-if-changed=build.rs");

    // Иконка и свойства файла попадают в exe через ресурсы MSVC.
    // Без компилятора ресурсов сборка продолжается: ярлык в установщике
    // всё равно берёт иконку из .ico.
    if std::env::var("CARGO_CFG_TARGET_ENV").as_deref() == Ok("msvc") {
        let version = std::env::var("CARGO_PKG_VERSION").unwrap_or_else(|_| "0.3.1".to_string());
        let mut res = winresource::WindowsResource::new();
        res.set_icon("installer/kogateway.ico");
        res.set("ProductName", "K.O. Gateway");
        res.set("FileDescription", "K.O. Gateway — VPN для Windows");
        res.set("CompanyName", "K.O. Gateway");
        res.set("LegalCopyright", "K.O. Gateway");
        res.set("OriginalFilename", "KOGateway.exe");
        res.set("ProductVersion", &version);
        res.set("FileVersion", &version);
        if let Err(err) = res.compile() {
            println!("cargo:warning=ресурсы exe не собраны: {err}");
        }
    }
}
