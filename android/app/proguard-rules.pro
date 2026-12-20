# WireGuard's native bridge and its Android VPN service use JNI/platform lookup.
-keepclasseswithmembernames,includedescriptorclasses class * { native <methods>; }
-keep class com.wireguard.android.backend.GoBackend { *; }
-keep class com.wireguard.android.backend.GoBackend$VpnService { *; }
-keep class dev.xiaotuan.app.ReconcileWorker { public <init>(...); }
-keepattributes Signature,InnerClasses,EnclosingMethod
