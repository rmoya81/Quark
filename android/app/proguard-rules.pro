# The page talks to the app through androidx.webkit's message listener: nothing reflective.
# ZXing's capture activity is started by class name from its manifest.
-keep class com.journeyapps.barcodescanner.** { *; }
