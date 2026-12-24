"""Table files in projects (Paket 14): recognise, prepare and hand out tables without giving anyone the file.

``formats`` recognises dates, times, money and numbers in German and English writing, ``prepare`` turns one
sheet into a prepared SQLite file (money as whole cents, date, weekday and minute as own columns, the original
row number kept), ``store`` keeps the file versions of a project and decides who may read which table.
"""
