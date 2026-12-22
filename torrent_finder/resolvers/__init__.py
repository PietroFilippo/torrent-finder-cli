"""Resolver layer for 'search by creator'.

Translates a person/company name into the list of works to search for, using
external metadata APIs (AniList, Jikan, TMDB, IGDB, Wikidata, Open Library). The
torrent backends stay keyword-only — this package is the lookup that sits in
front of them.
"""

# i18n: converted

from torrent_finder.resolvers.types import CreatorFacet, Entity, Work

__all__ = ["CreatorFacet", "Entity", "Work"]
