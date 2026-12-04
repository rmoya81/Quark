---
name: pruebas-concurrencia
description: Write a non-flaky test for threaded code — a race, or the order threads process work in. Use before testing threading, locks, or worker queues.
---

# Probar código concurrente sin que el test salga inestable

Un test de concurrencia falla de dos formas típicas, y cada una pide una
técnica distinta. Antes de escribir el test, identifica cuál de las dos
estás probando:

## 1. Reproducir una condición de carrera de forma determinista

Si quieres demostrar que dos hilos pisan una actualización compartida
(p. ej. un contador `+= 1` sin lock), no basta con lanzar muchos hilos y
esperar que falle "a veces": eso es un test flaky, no una prueba.

Fuerza la interferencia con una barrera (`threading.Barrier`) para que
todos los hilos lleguen al mismo punto conflictivo exactamente a la vez,
en vez de confiar en el azar del scheduler. Contra el código sin
proteger, el test debe fallar siempre (no solo a veces); contra el
código corregido, debe pasar siempre.

## 2. Verificar el ORDEN en que varios hilos procesan algo (p. ej. una cola con prioridad)

Aquí el error típico es verificar el orden mirando cuándo *termina* cada
trabajo (por ejemplo, el orden en que aparecen en una lista que cada
hilo rellena al acabar). Ese orden de finalización depende del
scheduler del sistema operativo, no de tu código — así que el test sale
inestable aunque la implementación sea correcta.

En vez de eso, instrumenta el propio método que *extrae* el siguiente
elemento a procesar (el punto donde de verdad se decide el orden), para
registrar ese orden de forma determinista, independientemente de cuánto
tarde después cada hilo en terminar su trabajo. Por ejemplo, si la cola
tiene un método privado que hace el "pop" bajo lock, envuélvelo
temporalmente en el test para anotar cada extracción, en vez de fiarte
del orden de finalización de los hilos.

Esto evita reescribir el test dos o tres veces tras verlo fallar de
forma intermitente: la decisión de qué instrumentar se toma antes de
escribir la primera versión, no después de que falle.
