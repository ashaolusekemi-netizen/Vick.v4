# gunicorn.conf.py
workers    = 2
threads    = 2
timeout    = 120
bind       = "0.0.0.0:10000"
accesslog  = "-"
errorlog   = "-"
loglevel   = "info"
