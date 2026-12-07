"""Normalización léxica de consultas para recuperación BM25."""
import re

_STOPWORDS={'a','al','algo','ante','bajo','con','contra','de','del','desde','durante','el','ella','en','entre',
    'era','es','esta','este','la','las','lo','los','más','muy','o','para','por','que','se','sin','sobre','su','sus',
    'un','una','uno','unos','unas','y','the','a','an','and','are','as','at','be','by','for','from','has','in','into',
    'is','it','of','on','or','that','the','to','with','what','which','who','how'}


def lexical_terms(query):
    tokens=re.findall(r'[\w.-]{2,}',query.casefold(),flags=re.UNICODE)
    original=re.findall(r'[\w.-]{2,}',query,flags=re.UNICODE)
    kept=[]
    for token in tokens:
        raw=next((value for value in original if value.casefold()==token),token)
        if token in _STOPWORDS and not (any(char.isupper() for char in raw) or any(char.isdigit() for char in token)):
            continue
        if token not in kept:kept.append(token)
    return kept or list(dict.fromkeys(tokens))
