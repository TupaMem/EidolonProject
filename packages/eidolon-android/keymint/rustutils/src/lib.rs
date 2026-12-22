//! The one call of AOSP's librustutils that the KeyMint HAL uses: reading a
//! system property.
pub mod android {
    pub mod system_properties {
        use std::ffi::{CStr, CString};

        /// The property's value, or `None` when it is not set.
        pub fn read(name: &str) -> Result<Option<String>, std::ffi::NulError> {
            let name = CString::new(name)?;
            Ok(get(&name))
        }

        #[cfg(target_os = "android")]
        fn get(name: &CStr) -> Option<String> {
            let mut value = [0 as libc::c_char; libc::PROP_VALUE_MAX as usize];
            // SAFETY: a NUL-terminated name, and a buffer of the size the call asks for.
            let n = unsafe { libc::__system_property_get(name.as_ptr(), value.as_mut_ptr()) };
            if n <= 0 {
                return None;
            }
            // SAFETY: the call wrote a NUL-terminated string.
            let v = unsafe { CStr::from_ptr(value.as_ptr()) };
            Some(v.to_string_lossy().into_owned())
        }

        #[cfg(not(target_os = "android"))]
        fn get(_name: &CStr) -> Option<String> {
            None
        }
    }
}
