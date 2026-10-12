import os

path = os.path.expanduser('~/kopstream/app.py')
with open(path, 'r', encoding='utf-8') as f:
    code = f.read()

# Eliminar todas las variaciones posibles de las etiquetas residuales
code = code.replace('{% raw %}', '')
code = code.replace('{% endraw %}', '')
code = code.replace('{%raw%}', '')
code = code.replace('{%endraw%}', '')
code = code.replace('{% raw %}\n', '')
code = code.replace('\n{% endraw %}', '')

with open(path, 'w', encoding='utf-8') as f:
    f.write(code)

print("ETIQUETAS RESIDUALES ELIMINADAS")
