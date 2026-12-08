/* The apps the CYD's launcher lists: /usr/share/APPLaunch/applications/<id>.desktop, the stock launcher's own list
   (plus our own for its built-in Store and Calculator). */
#ifndef CYD_DESKTOP_H
#define CYD_DESKTOP_H

struct app_entry { char id[64]; char name[48]; char exec[256]; }; /* id = desktop file name without .desktop */

int desktop_load(const char *dir, struct app_entry *out, int max);       /* count, sorted by name (no case); -1 no dir */
/* dir's apps plus extra's whose Exec program runs (relative: from root, a bare name: on PATH); dir's id wins. Count. */
int desktop_load_all(const char *dir, const char *extra, const char *root, struct app_entry *out, int max);
int desktop_parse(const char *text, const char *id, struct app_entry *e); /* 0 ok, -1 skip */
int desktop_argv(char *exec, char **argv, int max);                      /* splits exec in place; argc, -1 too many */

#endif
