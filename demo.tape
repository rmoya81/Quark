# VHS script for Quark's terminal UI demo GIF.
#
# Install VHS (https://github.com/charmbracelet/vhs), then from the repo root:
#   vhs docs/demo.tape
# writes docs/demo.gif. See docs/demo.md for prerequisites and what to check
# before publishing the result anywhere.

Output docs/demo.gif

Set Shell "bash"
Set FontSize 16
Set Width 1000
Set Height 620
Set Theme "Dracula"
Set TypingSpeed 60ms

Type "quark tui"
Enter
Sleep 2s

Type "Lee el README y dime en una frase qué hace este proyecto"
Enter
Sleep 5s

Type "Añade un run_shell de ejemplo: lista los archivos del repo"
Enter
Sleep 2s
Enter
Sleep 3s

Type "/fork rama-demo"
Enter
Sleep 2s

Type "exit"
Enter
Sleep 1s
